from core.exceptions import BaseAppException


class SiteNotFoundException(BaseAppException):
    status_code = 404
    code = "stock_site_not_found"
    message = "Stock site not found."


class InvalidStockLineException(BaseAppException):
    status_code = 400
    code = "stock_line_invalid"
    message = "This stock line is not valid."


class StockInsufficientException(BaseAppException):
    status_code = 409
    code = "stock_insufficient"
    message = "There is not enough stock for this."

    def __init__(self, item_id, location_id, available):
        super().__init__()
        self.diagnostics = {"item_id": str(item_id), "location_id": str(location_id), "available": str(available)}


class StockValueException(BaseAppException):
    status_code = 409
    code = "stock_value_mismatch"
    message = "The value left would not match the quantity left. A cost correction is needed first."


class TransferPolicyMissingException(BaseAppException):
    status_code = 409
    code = "transfer_policy_missing"
    message = "Moving goods between separately valued sites is not switched on."


class AlreadyReversedException(BaseAppException):
    status_code = 409
    code = "document_already_reversed"
    message = "This document was already reversed."


class NotReversibleException(BaseAppException):
    status_code = 409
    code = "document_not_reversible"
    message = "This document cannot be reversed. Record a new one instead."


class DocumentNotFoundException(BaseAppException):
    status_code = 404
    code = "stock_document_not_found"
    message = "Stock document not found."


class StockBusyException(BaseAppException):
    status_code = 409
    code = "stock_busy"
    message = "Someone else is working with the same goods. Try again."


class DiscrepancyException(BaseAppException):
    status_code = 409
    code = "discrepancy_invalid"
    message = "This does not fit what is still unexplained."
