from core.exceptions import BaseAppException


class LoyaltyDisabledException(BaseAppException):
    status_code = 400
    code = "loyalty_disabled"
    message = "This business has no loyalty club right now."


class RewardNotFoundException(BaseAppException):
    status_code = 404
    code = "reward_not_found"
    message = "Reward not found."


class RewardUnavailableException(BaseAppException):
    status_code = 400
    code = "reward_unavailable"
    message = "This reward can't be redeemed right now."


class RewardTierTooLowException(BaseAppException):
    status_code = 400
    code = "reward_tier_too_low"
    message = "Your tier is too low for this reward."


class NotEnoughPointsException(BaseAppException):
    status_code = 400
    code = "not_enough_points"
    message = "Not enough points."


class RedemptionNotFoundException(BaseAppException):
    status_code = 404
    code = "redemption_not_found"
    message = "Code not found."


class RedemptionClosedException(BaseAppException):
    status_code = 400
    code = "redemption_closed"
    message = "This code was already used or given back."
