from core.exceptions import BaseAppException


class ReservationNotFoundException(BaseAppException):
    status_code = 404
    code = "reservation_not_found"
    message = "Reservation not found."


class ReservationsDisabledException(BaseAppException):
    status_code = 400
    code = "reservations_disabled"
    message = "Reservations are not enabled for this branch."


class InvalidReservationStatusTransitionException(BaseAppException):
    status_code = 400
    code = "invalid_reservation_status_transition"
    message = "This reservation status transition is not allowed."


class ReservationNotCancellableException(BaseAppException):
    status_code = 400
    code = "reservation_not_cancellable"
    message = "Reservation can no longer be cancelled."


class ReservationAlreadyCancelledException(BaseAppException):
    status_code = 400
    code = "reservation_already_cancelled"
    message = "Reservation is already cancelled."


class ReservationTimeUnavailableException(BaseAppException):
    status_code = 400
    code = "reservation_time_unavailable"
    message = "This time is not available. Please choose another one."


class ReservationAlreadyBookedException(BaseAppException):
    status_code = 400
    code = "reservation_already_booked"
    message = "You already have a reservation here around this time."


class ReservationDurationUnavailableException(BaseAppException):
    status_code = 400
    code = "reservation_duration_unavailable"
    message = "The time after this reservation is not free that long."


class ReservationNotAdjustableException(BaseAppException):
    status_code = 400
    code = "reservation_not_adjustable"
    message = "The length of a finished or cancelled reservation cannot change."


class ReservationNotMovableException(BaseAppException):
    status_code = 400
    code = "reservation_not_movable"
    message = "Only an open reservation that has not started can be moved."


class PartySizeExceedsCapacityException(BaseAppException):
    status_code = 400
    code = "party_size_exceeds_capacity"
    message = "Party size exceeds this branch's maximum capacity."


class ReservationTableUnavailableException(BaseAppException):
    """The chosen table is taken at that time, or does not suit the party."""

    status_code = 400
    code = "reservation_table_unavailable"
    message = "That table is not free for this reservation."


class WaitlistEntryNotFoundException(BaseAppException):
    status_code = 404
    code = "waitlist_entry_not_found"
    message = "This guest is not on the waitlist."


class WaitlistEntryClosedException(BaseAppException):
    """Seated, booked, gone or expired: nothing more can be done with it."""

    status_code = 400
    code = "waitlist_entry_closed"
    message = "This guest is no longer waiting."


class WaitlistTimeOpenException(BaseAppException):
    """The waitlist is for full times; a free one is simply booked."""

    status_code = 400
    code = "waitlist_time_open"
    message = "That time can still be booked."


class WaitlistTimeUnavailableException(BaseAppException):
    status_code = 400
    code = "waitlist_time_unavailable"
    message = "That time is not one of the branch's times on that day."


class WaitlistAlreadyJoinedException(BaseAppException):
    status_code = 400
    code = "waitlist_already_joined"
    message = "You are already on this branch's waitlist for that day."
