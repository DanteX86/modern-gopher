"""Offline tests for the plugin base classes, registry and manager."""

import json
import socket
import sys
import textwrap

import pytest

from modern_gopher.core.types import GopherItem, GopherItemType
from modern_gopher.plugins import (
    BasePlugin,
    ContentProcessor,
    ItemTypeHandler,
    PluginManager,
    PluginRegistry,
    ProtocolExtension,
)
from modern_gopher.plugins import manager as manager_module
from modern_gopher.plugins import registry as registry_module
from modern_gopher.plugins.base import PluginMetadata

TEXT = GopherItemType.TEXT_FILE
DIRECTORY = GopherItemType.DIRECTORY


class Recorder:
    """Shared behavior for test plugins: a name and a log of lifecycle calls."""

    def __init__(self, name="plugin", fail_on=()):
        super().__init__()
        self.name = name
        self.fail_on = fail_on
        self.calls = []

    @property
    def metadata(self):
        return PluginMetadata(self.name, "1.0", "Tester", "A test plugin")

    def _record(self, call):
        self.calls.append(call)
        if call in self.fail_on:
            raise RuntimeError(f"{call} failed")

    def on_enable(self):
        self._record("enable")

    def on_disable(self):
        self._record("disable")

    def on_configure(self, config):
        self._record("configure")

    def initialize(self):
        self._record("initialize")

    def cleanup(self):
        self._record("cleanup")


class Plain(Recorder, BasePlugin):
    pass


class Handler(Recorder, ItemTypeHandler):
    def __init__(self, name="handler", types=(TEXT,), priority=0, accepts=True, **kwargs):
        super().__init__(name, **kwargs)
        self.types, self.priority, self.accepts = types, priority, accepts

    def can_handle(self, item_type, content):
        return self.accepts

    def process_content(self, item_type, content, item=None):
        self._record("process")
        return f"{self.name}({content})", {"handled_by": self.name}

    def get_supported_types(self):
        return list(self.types)

    def get_priority(self):
        return self.priority


class Processor(Recorder, ContentProcessor):
    def __init__(self, name="processor", order=100, wants=True, **kwargs):
        super().__init__(name, **kwargs)
        self.order, self.wants = order, wants

    def process(self, content, metadata):
        self._record("process")
        return f"{self.name}[{content}]", metadata

    def should_process(self, content, metadata):
        return self.wants

    def get_processing_order(self):
        return self.order


class Extension(Recorder, ProtocolExtension):
    pass


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """Fail any test that tries to open a network connection."""

    def refuse(*args, **kwargs):
        raise AssertionError("Plugin tests must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture
def registry(monkeypatch):
    """Give each test its own registry in place of the global one."""
    fresh = PluginRegistry()
    monkeypatch.setattr(registry_module, "_registry", fresh)
    return fresh


@pytest.fixture
def make_manager(tmp_path, registry):
    """Build managers that share one temporary config directory."""
    return lambda: PluginManager(str(tmp_path / "config"))


@pytest.fixture
def manager(make_manager):
    return make_manager()


def write_plugin(path, name, body=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    source = f"""
        from modern_gopher.plugins import BasePlugin
        from modern_gopher.plugins.base import PluginMetadata

        class FilePlugin(BasePlugin):
            @property
            def metadata(self):
                return PluginMetadata({name!r}, "2.0", "Tester", "From a file")
    """
    path.write_text(textwrap.dedent(source) + textwrap.dedent(body), encoding="utf-8")


def restart(registry, make_manager, *plugins):
    """Simulate a new run: same config file, freshly created plugins."""
    registry.clear()
    for plugin in plugins:
        registry.register_plugin(plugin)
    manager = make_manager()
    manager.initialize()
    return manager


class TestBaseClasses:
    def test_metadata_lists_are_not_shared(self):
        first = PluginMetadata("a", "1", "x", "y")
        first.dependencies.append("b")
        assert PluginMetadata("c", "1", "x", "y").dependencies == []

    def test_abstract_classes_cannot_be_created(self):
        for cls in (BasePlugin, ItemTypeHandler, ContentProcessor, ProtocolExtension):
            with pytest.raises(TypeError):
                cls()

    def test_enable_disable_and_configure_call_hooks(self):
        plugin = Plain()
        assert plugin.enabled
        plugin.disable()
        assert not plugin.enabled
        plugin.enable()
        assert plugin.enabled
        plugin.configure({"a": 1})
        plugin.configure({"b": 2})
        assert (plugin.get_config("a"), plugin.get_config("b")) == (1, 2)
        assert plugin.get_config("missing", "default") == "default"
        assert plugin.calls == ["disable", "enable", "configure", "configure"]

    def test_protocol_extension_passes_data_through_by_default(self):
        extension = Extension()
        assert extension.modify_request("host", "/path", 70) == ("host", "/path", 70)
        assert extension.process_response(b"data", "host", "/path") == b"data"
        assert extension.get_supported_features() == []

    def test_default_hooks_and_ordering(self):
        class MinimalHandler(ItemTypeHandler):
            metadata = PluginMetadata("h", "1", "x", "y")

            def can_handle(self, item_type, content):
                return True

            def process_content(self, item_type, content, item=None):
                return content, {}

        class MinimalProcessor(ContentProcessor):
            metadata = PluginMetadata("p", "1", "x", "y")

            def process(self, content, metadata):
                return content, metadata

        handler, processor = MinimalHandler(), MinimalProcessor()
        assert (handler.get_supported_types(), handler.get_priority()) == ([], 0)
        assert processor.should_process("", {}) is True
        assert processor.get_processing_order() == 100
        for plugin in (handler, processor):
            plugin.initialize()
            plugin.disable()
            plugin.enable()
            plugin.configure({})
            plugin.cleanup()


class TestRegistry:
    def test_rejects_objects_that_are_not_plugins(self, registry):
        with pytest.raises(TypeError, match="must inherit from BasePlugin"):
            registry.register_plugin(object())
        assert registry.get_all_plugins() == {}

    def test_each_kind_is_registered_and_unregistered(self, registry):
        handler, processor, extension = Handler(), Processor(), Extension("extension")
        for plugin in (handler, processor, extension):
            registry.register_plugin(plugin)

        assert registry.get_plugin("handler") is handler
        assert registry.get_item_handlers(TEXT) == [handler]
        assert registry.get_item_handlers(DIRECTORY) == []
        assert registry.get_all_item_handlers() == [handler]
        assert registry.get_content_processors() == [processor]
        assert registry.get_protocol_extensions() == [extension]

        for name in ("handler", "processor", "extension"):
            assert registry.unregister_plugin(name) is True
        assert registry.get_all_plugins() == {}
        assert registry.get_item_handlers(TEXT) == []
        assert registry.get_content_processors() == []
        assert registry.get_protocol_extensions() == []
        assert handler.calls == processor.calls == extension.calls == ["cleanup"]

    def test_unknown_names(self, registry):
        assert registry.get_plugin("missing") is None
        assert registry.unregister_plugin("missing") is False

    def test_handler_without_types_is_offered_every_type(self, registry):
        handler = Handler(types=())
        registry.register_plugin(handler)
        assert all(registry.get_item_handlers(kind) == [handler] for kind in GopherItemType)

    def test_ordering(self, registry):
        for plugin in (Handler("low", priority=1), Handler("high", priority=9)):
            registry.register_plugin(plugin)
        for plugin in (Processor("late", order=200), Processor("early", order=5)):
            registry.register_plugin(plugin)
        assert [h.name for h in registry.get_item_handlers(TEXT)] == ["high", "low"]
        assert [p.name for p in registry.get_content_processors()] == ["early", "late"]

    def test_disabled_plugins_are_left_out(self, registry):
        plugins = [Handler(), Processor(), Extension("extension")]
        for plugin in plugins:
            registry.register_plugin(plugin)
            plugin.disable()
        assert registry.get_enabled_plugins() == {}
        assert registry.get_item_handlers(TEXT) == registry.get_all_item_handlers() == []
        assert registry.get_content_processors() == registry.get_protocol_extensions() == []
        assert len(registry.get_all_plugins()) == 3

    def test_returned_dictionary_is_a_copy(self, registry):
        registry.register_plugin(Plain())
        registry.get_all_plugins().clear()
        assert "plugin" in registry.get_all_plugins()

    def test_cleanup_errors_do_not_block_removal(self, registry, caplog):
        registry.register_plugin(Plain("one", fail_on=("cleanup",)))
        assert registry.unregister_plugin("one") is True
        survivor = Plain("three")
        registry.register_plugin(Plain("two", fail_on=("cleanup",)))
        registry.register_plugin(survivor)
        registry.clear()
        assert registry.get_all_plugins() == {}
        assert survivor.calls == ["cleanup"]
        assert "Error cleaning up plugin one" in caplog.text
        assert "Error cleaning up plugin two" in caplog.text

    def test_same_name_replaces_the_named_plugin(self, registry, caplog):
        registry.register_plugin(Plain("same"))
        newer = Plain("same")
        registry.register_plugin(newer)
        assert registry.get_all_plugins() == {"same": newer}
        assert "already registered" in caplog.text

    def test_replaced_plugin_stops_processing(self, registry):
        older, newer = Processor("same"), Processor("same")
        registry.register_plugin(older)
        registry.register_plugin(newer)
        assert registry.get_content_processors() == [newer]
        assert older.calls == ["cleanup"]

    def test_registering_the_same_plugin_twice_changes_nothing(self, registry):
        plugin = Processor()
        registry.register_plugin(plugin)
        registry.register_plugin(plugin)
        assert registry.get_content_processors() == [plugin]
        assert plugin.calls == []


class TestConfiguration:
    def test_first_run_writes_defaults(self, manager):
        manager.initialize()
        saved = json.loads(manager.config_file.read_text(encoding="utf-8"))
        assert saved == {
            "enabled_plugins": [],
            "disabled_plugins": [],
            "plugin_settings": {},
            "auto_load_plugins": True,
            "plugin_paths": [str(manager.plugins_dir)],
        }

    def test_default_location_is_under_home(self, monkeypatch, tmp_path, registry):
        monkeypatch.setenv("HOME", str(tmp_path))
        assert PluginManager().config_dir == tmp_path / ".config" / "modern-gopher"

    def test_invalid_json_is_logged_and_left_in_place(self, manager, caplog):
        manager.config_file.write_text("{not json", encoding="utf-8")
        manager.initialize()
        assert "Failed to load plugin configuration" in caplog.text
        assert manager.config_file.read_text(encoding="utf-8") == "{not json"

    def test_save_failure_is_logged(self, manager, caplog):
        manager.config_file.mkdir()
        manager.save_configuration()
        assert "Failed to save plugin configuration" in caplog.text

    def test_saved_settings_and_enabled_list_are_applied(self, manager, registry):
        chosen, other = Plain("chosen"), Plain("other")
        registry.register_plugin(chosen)
        registry.register_plugin(other)
        manager.config_file.write_text(
            json.dumps(
                {
                    "auto_load_plugins": False,
                    "enabled_plugins": ["chosen"],
                    "plugin_settings": {"chosen": {"width": 80}},
                }
            ),
            encoding="utf-8",
        )
        manager.initialize()
        assert chosen.get_config("width") == 80
        assert (chosen.enabled, other.enabled) == (True, False)
        assert chosen.calls == ["configure", "enable", "initialize"]

    def test_configure_and_initialize_errors_do_not_stop_others(self, manager, registry, caplog):
        bad, good = Plain("bad", fail_on=("configure", "initialize")), Plain("good")
        registry.register_plugin(bad)
        registry.register_plugin(good)
        manager._config = {"plugin_settings": {"bad": {"a": 1}}}
        manager._configure_plugins()
        assert "Failed to configure plugin bad" in caplog.text
        assert "Failed to initialize plugin bad" in caplog.text
        assert good.calls == ["enable", "initialize"]

    def test_enable_error_does_not_stop_others(self, manager, registry, caplog):
        bad, good = Plain("bad", fail_on=("enable",)), Plain("good")
        registry.register_plugin(bad)
        registry.register_plugin(good)
        manager._configure_plugins()
        assert good.calls == ["enable", "initialize"]
        assert not bad.enabled
        assert "initialize" not in bad.calls
        assert "Failed to enable or disable plugin bad" in caplog.text

    def test_enable_disable_and_configure_are_saved(self, manager, registry):
        plugin = Plain("one")
        registry.register_plugin(plugin)
        assert manager.enable_plugin("one") is True
        assert manager.configure_plugin("one", {"a": 1}) is True
        saved = json.loads(manager.config_file.read_text(encoding="utf-8"))
        assert saved == {"disabled_plugins": [], "plugin_settings": {"one": {"a": 1}}}
        assert manager.disable_plugin("one") is True
        assert not plugin.enabled
        saved = json.loads(manager.config_file.read_text(encoding="utf-8"))
        assert saved["disabled_plugins"] == ["one"]

    def test_changes_to_unknown_plugins_are_refused(self, manager):
        assert manager.enable_plugin("missing") is False
        assert manager.disable_plugin("missing") is False
        assert manager.configure_plugin("missing", {}) is False
        assert not manager.config_file.exists()

    def test_failed_configure_is_not_saved(self, manager, registry, caplog):
        registry.register_plugin(Plain("bad", fail_on=("configure",)))
        assert manager.configure_plugin("bad", {"a": 1}) is False
        assert not manager.config_file.exists()
        assert "Failed to configure plugin bad" in caplog.text

    def test_disabled_plugin_stays_disabled_after_restart(self, make_manager, registry):
        restart(registry, make_manager, Plain("one")).disable_plugin("one")
        manager = restart(registry, make_manager, Plain("one"))
        assert not registry.get_plugin("one").enabled
        manager.enable_plugin("one")
        restart(registry, make_manager, Plain("one"))
        assert registry.get_plugin("one").enabled

    def test_enabled_list_still_limits_plugins(self, make_manager, registry):
        def enabled_after_restart():
            manager = restart(registry, make_manager, *map(Plain, ("one", "two", "three")))
            return manager, set(registry.get_enabled_plugins())

        make_manager().config_file.write_text('{"enabled_plugins": ["one"]}', encoding="utf-8")
        manager, enabled = enabled_after_restart()
        assert enabled == {"one"}
        manager.enable_plugin("two")
        manager, enabled = enabled_after_restart()
        assert enabled == {"one", "two"}
        # Turning off every listed plugin must not turn on the unlisted one.
        manager.disable_plugin("one")
        manager.disable_plugin("two")
        assert enabled_after_restart()[1] == set()

    def test_enabling_one_plugin_keeps_others_after_restart(self, make_manager, registry):
        restart(registry, make_manager, Plain("one"), Plain("two")).enable_plugin("one")
        assert registry.get_plugin("two").enabled
        restart(registry, make_manager, Plain("one"), Plain("two"))
        assert registry.get_plugin("two").enabled

    def test_settings_added_in_steps_survive_restart(self, make_manager, registry):
        manager = restart(registry, make_manager, Plain("one"))
        manager.configure_plugin("one", {"a": 1})
        manager.configure_plugin("one", {"b": 2})
        restart(registry, make_manager, Plain("one"))
        plugin = registry.get_plugin("one")
        assert (plugin.get_config("a"), plugin.get_config("b")) == (1, 2)


class TestDiscovery:
    def test_loads_files_and_packages(self, manager, registry, monkeypatch):
        write_plugin(manager.plugins_dir / "single.py", "from-file")
        write_plugin(manager.plugins_dir / "mg_test_package" / "__init__.py", "from-package")
        (manager.plugins_dir / "notes.txt").write_text("ignored", encoding="utf-8")
        (manager.plugins_dir / "not_a_package").mkdir()
        path_before = list(sys.path)
        try:
            manager.initialize()
        finally:
            sys.modules.pop("mg_test_package", None)
        assert set(registry.get_all_plugins()) == {"from-file", "from-package"}
        assert sys.path == path_before

    def test_package_parent_already_on_path_is_kept(self, manager, registry, monkeypatch):
        monkeypatch.syspath_prepend(str(manager.plugins_dir))
        write_plugin(manager.plugins_dir / "mg_test_on_path" / "__init__.py", "on-path")
        try:
            manager.initialize()
        finally:
            sys.modules.pop("mg_test_on_path", None)
        assert registry.get_plugin("on-path")
        assert str(manager.plugins_dir) in sys.path

    def test_broken_plugins_do_not_stop_others(self, manager, registry, caplog):
        folder = manager.plugins_dir
        (folder / "syntax.py").write_text("def broken(:\n", encoding="utf-8")
        write_plugin(
            folder / "init.py",
            "never",
            "FilePlugin.__init__ = lambda self: 1 / 0\n",
        )
        (folder / "mg_test_broken").mkdir()
        (folder / "mg_test_broken" / "__init__.py").write_text(
            "raise RuntimeError('broken package')\n", encoding="utf-8"
        )
        write_plugin(folder / "working.py", "working")
        manager.initialize()
        assert set(registry.get_all_plugins()) == {"working"}
        assert "Failed to load plugin file" in caplog.text
        assert "Failed to instantiate plugin FilePlugin from init.py" in caplog.text
        assert "Failed to load plugin package" in caplog.text

    def test_missing_loader_is_logged(self, manager, registry, monkeypatch, caplog):
        monkeypatch.setattr(
            manager_module.importlib.util, "spec_from_file_location", lambda *args: None
        )
        manager._load_plugin_file(manager.plugins_dir / "plugin.py")
        assert "Could not load spec" in caplog.text

    def test_auto_load_can_be_turned_off(self, manager, registry):
        write_plugin(manager.plugins_dir / "single.py", "from-file")
        manager.config_file.write_text('{"auto_load_plugins": false}', encoding="utf-8")
        manager.initialize()
        assert registry.get_all_plugins() == {}

    def test_extra_paths_are_used_and_missing_ones_skipped(self, manager, registry, tmp_path):
        write_plugin(tmp_path / "extra" / "single.py", "extra")
        paths = [str(tmp_path / "absent"), str(tmp_path / "extra")]
        manager.config_file.write_text(json.dumps({"plugin_paths": paths}), encoding="utf-8")
        manager.initialize()
        assert set(registry.get_all_plugins()) == {"extra"}


class TestProcessing:
    def test_content_is_unchanged_without_plugins(self, manager):
        content, metadata = manager.process_content(TEXT, "hello")
        assert content == "hello"
        assert metadata == {
            "item_type": TEXT,
            "original_content": "hello",
            "processing_steps": [],
        }

    @pytest.mark.parametrize(
        "raw, expected", [("café".encode("utf-8"), "café"), (b"caf\xe9", "café")]
    )
    def test_bytes_are_decoded(self, manager, raw, expected):
        assert manager.process_content(TEXT, raw)[0] == expected

    def test_item_details_are_added(self, manager):
        item = GopherItem(TEXT, "Label", "/file", "example.test", 70)
        metadata = manager.process_content(TEXT, "x", item)[1]
        assert (metadata["host"], metadata["port"]) == ("example.test", 70)
        assert (metadata["selector"], metadata["display_string"]) == ("/file", "Label")

    def test_best_matching_handler_runs_before_ordered_processors(self, manager, registry):
        for plugin in (
            Processor("last", order=9),
            Processor("first", order=1),
            Processor("skipped", wants=False),
            Handler("low", priority=1),
            Handler("best", priority=5),
            Handler("declines", priority=9, accepts=False),
        ):
            registry.register_plugin(plugin)
        content, metadata = manager.process_content(TEXT, "x")
        assert content == "last[first[best(x)]]"
        assert metadata["handled_by"] == "best"
        assert metadata["original_content"] == "x"
        assert metadata["processing_steps"] == [
            "ItemHandler: best",
            "ContentProcessor: first",
            "ContentProcessor: last",
        ]

    def test_handlers_ignore_other_item_types(self, manager, registry):
        registry.register_plugin(Handler())
        assert manager.process_content(DIRECTORY, "x")[0] == "x"

    def test_errors_fall_through_to_the_next_plugin(self, manager, registry, caplog):
        for plugin in (
            Handler("bad-handler", priority=9, fail_on=("process",)),
            Handler("good-handler"),
            Processor("bad-processor", order=1, fail_on=("process",)),
            Processor("good-processor", order=2),
        ):
            registry.register_plugin(plugin)
        content, metadata = manager.process_content(TEXT, "x")
        assert content == "good-processor[good-handler(x)]"
        assert metadata["processing_steps"] == [
            "ItemHandler: good-handler",
            "ContentProcessor: good-processor",
        ]
        assert "Error in item handler bad-handler" in caplog.text
        assert "Error in content processor bad-processor" in caplog.text


class TestLifecycle:
    def test_plugin_info(self, manager, registry):
        registry.register_plugin(Plain("one"))
        assert manager.get_plugin_info() == {
            "one": {
                "name": "one",
                "version": "1.0",
                "author": "Tester",
                "description": "A test plugin",
                "enabled": True,
                "type": "Plain",
                "dependencies": [],
                "supported_item_types": [],
            }
        }

    def test_shutdown_cleans_up_plugins(self, manager, registry):
        plugin = Plain()
        registry.register_plugin(plugin)
        manager.shutdown()
        assert plugin.calls == ["cleanup"]
        assert registry.get_all_plugins() == {}

    def test_get_manager_reuses_one_manager(self, monkeypatch, registry, tmp_path):
        monkeypatch.setattr(manager_module, "_manager", None)
        first = manager_module.get_manager(str(tmp_path))
        assert first.registry is registry
        assert manager_module.get_manager() is first
