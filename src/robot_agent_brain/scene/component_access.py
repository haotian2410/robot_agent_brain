"""Read-only typed component access; retains one canonical Scene object."""
import math

from ..contracts.scene import COMPONENT_PROPERTIES


def measured_open(current, limits):
    """Tri-state evidence for a joint with its closed stop at zero."""
    if (current is None or not limits or len(limits) != 2 or 0.0 not in limits
            or not all(math.isfinite(q) for q in (*limits, current))
            or limits[0] >= limits[1] or not limits[0] <= current <= limits[1]):
        return None
    return not math.isclose(current, 0., abs_tol=1e-5)


class SceneIndex:
    def __init__(self, scene):
        self.scene = scene
        self._objects = {obj.object_id_in_scene: obj for obj in scene.objects}

    def object(self, identifier):
        try:
            return self._objects[identifier]
        except KeyError as exc:
            raise LookupError(f"scene_object_missing: {identifier}") from exc

    def component(self, identifier, component_type):
        return next((c for c in self.object(identifier).components if c.component_type == component_type), None)

    def properties(self, identifier, component_type):
        component = self.component(identifier, component_type)
        if component is None:
            return None
        model = COMPONENT_PROPERTIES[component_type]
        # A passive driver can also carry embedded OLS attachment metadata.
        # Validate the known fields in the typed view, otherwise an extra
        # key bypasses the validator that flattens grouped joint sequences.
        # Keep every extension verbatim on the original SceneComponent.
        properties = component.properties
        if component_type == "RobotDriver":
            properties = {k: v for k, v in properties.items() if k in model.model_fields}
        try:
            return model.model_validate(properties)
        except Exception:
            # Web Scene v1 is intentionally lossless and permissive.  Keep
            # malformed/unknown fields in the raw component while exposing a
            # safe typed view with component defaults to Brain algorithms.
            values = {}
            for name, field in model.model_fields.items():
                if name in component.properties:
                    values[name] = component.properties[name]
                elif not field.is_required():
                    values[name] = field.default_factory() if field.default_factory is not None else field.default
                else:
                    values[name] = None
            return model.model_construct(**values)

    def transform(self, identifier):
        return self.properties(identifier, "Transform")

    def metadata_ref(self, identifier):
        value = self.properties(identifier, "MetadataRef")
        return value.path if value is not None else None

    def metadata_ref_properties(self, identifier):
        return self.properties(identifier, "MetadataRef")

    def metadata_type(self, identifier):
        value = self.metadata_ref_properties(identifier)
        return value.type if value is not None else None

    def semantic(self, identifier):
        return self.properties(identifier, "Semantic")

    def robot_driver(self, identifier):
        return self.properties(identifier, "RobotDriver")

    def arm_root_ids(self):
        roots = set()
        for oid in self._objects:
            driver = self.robot_driver(oid)
            if self.metadata_type(oid) != "robot" or driver is None or driver.role != "arm":
                continue
            attachment = self.properties(oid, "RobotAttachment")
            if attachment and attachment.parent_object_id in self._objects and self.robot_driver(attachment.parent_object_id):
                parent = self.robot_driver(attachment.parent_object_id)
                if parent.role == "arm" and self.metadata_type(attachment.parent_object_id) == "robot":
                    continue
            roots.add(oid)
        return roots

    def semantic_objects(self):
        return [obj for obj in self.scene.objects if self.component(obj.object_id_in_scene, "Semantic") is not None]
