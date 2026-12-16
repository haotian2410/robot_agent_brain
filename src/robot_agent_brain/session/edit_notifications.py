"""Session-local ledger of user edits reported to Control."""
from pydantic import BaseModel, Field


class DispatchEditNotice(BaseModel, frozen=True):
    revision: int = Field(ge=0)
    scene_edited: bool


class SceneEditNotifications(BaseModel):
    revision: int = Field(default=0, ge=0)
    acknowledged_revision: int | None = Field(default=None, ge=0)
    requests: dict[str, DispatchEditNotice] = Field(default_factory=dict)

    def prepare(self, request_id: str) -> DispatchEditNotice:
        if request_id not in self.requests:
            self.requests[request_id] = DispatchEditNotice(
                revision=self.revision, scene_edited=self.acknowledged_revision != self.revision)
        return self.requests[request_id]

    def acknowledge(self, request_id: str) -> None:
        revision = self.requests[request_id].revision
        if self.acknowledged_revision is None or revision > self.acknowledged_revision:
            self.acknowledged_revision = revision
