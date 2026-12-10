import unittest
from dataclasses import replace

from m_agent.bootstrap import build_registry
from m_agent.contracts.data import Registered, Rejected, SchemaRef
from m_agent.registry import SubsystemRegistry
from m_agent.subsystems.execution.time_query import TimeQuerySubsystem


class RegistryTests(unittest.TestCase):
    def test_builtins_registered_without_starting(self):
        registry = build_registry()
        self.assertEqual([item.category for item in registry.list_descriptors()],
                         ["perception", "execution", "execution", "memory"])
        self.assertEqual(sum(len(item.capabilities) for item in registry.list_descriptors()), 5)
        for descriptor in registry.list_descriptors():
            self.assertEqual(registry.get(descriptor.subsystem_id).sample(1).snapshot.lifecycle, "registered")
        binding = registry.resolve("execution.time", "clock.now")
        self.assertIs(binding.instance, registry.get("execution.time"))
        self.assertEqual(binding.capability.call_mode, "direct")
        self.assertFalse(hasattr(binding.instance, "cancel"))

    def test_duplicate_and_wrong_category_do_not_replace_instances(self):
        registry = SubsystemRegistry()
        original = TimeQuerySubsystem()
        self.assertIsInstance(registry.register_execution(original), Registered)
        self.assertEqual(registry.register_execution(TimeQuerySubsystem()).error.code, "duplicate_subsystem_id")
        self.assertIs(registry.get(original.descriptor.subsystem_id), original)
        self.assertEqual(registry.register_memory(TimeQuerySubsystem("other")).error.code, "category_mismatch")
        self.assertEqual(len(registry.list_descriptors()), 1)

    def test_unknown_schema_version_and_invalid_capability_rejected(self):
        for change, expected in (({"protocol_version": "999"}, "incompatible_protocol"),
                                 ({"capabilities": ()}, "invalid_descriptor")):
            module = TimeQuerySubsystem()
            module._descriptor = replace(module.descriptor, **change)
            self.assertEqual(SubsystemRegistry().register_execution(module).error.code, expected)
        for change in ({"input_schema": SchemaRef("missing")}, {"supports_cancel": True},
                       {"default_wait_ms": 0}, {"entrypoint": "submit"}):
            module = TimeQuerySubsystem()
            module._descriptor = replace(module.descriptor, capabilities=(replace(module.descriptor.capabilities[0], **change),))
            self.assertIsInstance(SubsystemRegistry().register_execution(module), Rejected)

    def test_wrong_async_shape_and_missing_method_rejected(self):
        class WrongTime(TimeQuerySubsystem):
            def call(self, request, wait=None):
                raise AssertionError("Registry must not call this")

        self.assertIsInstance(SubsystemRegistry().register_execution(WrongTime()), Rejected)
        module = TimeQuerySubsystem()
        module.sample = None
        self.assertIsInstance(SubsystemRegistry().register_execution(module), Rejected)

    def test_descriptor_and_listing_are_immutable(self):
        registry = build_registry()
        listing = registry.list_descriptors("execution")
        self.assertIsInstance(listing, tuple)
        with self.assertRaises(AttributeError):
            listing[0].category = "memory"
        with self.assertRaises(KeyError):
            registry.resolve("execution.time", "speech.speak")


if __name__ == "__main__":
    unittest.main()
