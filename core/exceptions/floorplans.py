from .base import BaseAppException

__all__ = [
    "FloorPlanVersionConflictException",
    "FloorPlanExistsException",
    "FloorPlanEmptyException",
]


class FloorPlanVersionConflictException(BaseAppException):
    status_code = 409
    code = "floor_plan_version_conflict"
    message = "The floor plan was changed by someone else. Reload it and make your changes again."


class FloorPlanExistsException(BaseAppException):
    status_code = 409
    code = "floor_plan_exists"
    message = "Some branches already have a floor plan. Confirm to replace it."

    def __init__(self, branch_ids):
        super().__init__()
        self.diagnostics = {"branch_ids": [str(b) for b in branch_ids]}


class FloorPlanEmptyException(BaseAppException):
    status_code = 400
    code = "floor_plan_empty"
    message = "This branch has no floor plan to copy yet."
