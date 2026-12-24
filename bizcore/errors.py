from core.exceptions import BaseAppException


class ModuleOffException(BaseAppException):
    status_code = 403
    code = "module_off"
    message = "This part is not switched on for this business."


class ModuleTransitionException(BaseAppException):
    status_code = 409
    code = "module_transition"
    message = "The module cannot go from its current state to this one."


class ModuleNotReadyException(BaseAppException):
    status_code = 409
    code = "module_not_ready"
    message = "Some settings must be decided before the module is switched on."

    def __init__(self, missing):
        super().__init__()
        self.diagnostics = {"missing": sorted(missing)}


class VersionConflictException(BaseAppException):
    status_code = 409
    code = "version_conflict"
    message = "Someone else changed this. Reload it and try again."


class RequestKeyReusedException(BaseAppException):
    status_code = 409
    code = "idempotency_key_reused"
    message = "This request key was already used for something else."


class ReasonRequiredException(BaseAppException):
    status_code = 400
    code = "reason_required"
    message = "Give a reason."


class ApprovalRequiredException(BaseAppException):
    status_code = 409
    code = "approval_required"
    message = "This needs approval first."


class ApprovalNotFoundException(BaseAppException):
    status_code = 404
    code = "approval_not_found"
    message = "Approval request not found."


class ApprovalClosedException(BaseAppException):
    status_code = 409
    code = "approval_closed"
    message = "This approval request is no longer open."


class AlreadyReviewedException(BaseAppException):
    status_code = 409
    code = "already_reviewed"
    message = "This does not wait for a review."


class SelfApprovalException(BaseAppException):
    status_code = 403
    code = "self_approval"
    message = "You cannot approve your own request."


class InvalidPolicyException(BaseAppException):
    status_code = 400
    code = "invalid_policy"
    message = "These approval limits are not valid."
