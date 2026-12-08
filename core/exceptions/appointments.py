from core.exceptions import BaseAppException


class AppointmentNotFoundException(BaseAppException):
    status_code = 404
    code = "appointment_not_found"
    message = "Appointment not found."


class AppointmentsDisabledException(BaseAppException):
    status_code = 400
    code = "appointments_disabled"
    message = "This branch does not take appointments."


class AppointmentServiceUnavailableException(BaseAppException):
    status_code = 400
    code = "appointment_service_unavailable"
    message = "This service cannot be booked."


class AppointmentProviderUnavailableException(BaseAppException):
    status_code = 400
    code = "appointment_provider_unavailable"
    message = "This person does not offer this service."


class AppointmentTimeUnavailableException(BaseAppException):
    status_code = 400
    code = "appointment_time_unavailable"
    message = "This time is not available. Please choose another one."


class AppointmentAlreadyBookedException(BaseAppException):
    status_code = 400
    code = "appointment_already_booked"
    message = "You already have an appointment here at this time."


class AppointmentNotChangeableException(BaseAppException):
    status_code = 400
    code = "appointment_not_changeable"
    message = "Only an open appointment that has not started can be changed."


class InvalidAppointmentStatusTransitionException(BaseAppException):
    status_code = 400
    code = "invalid_appointment_status_transition"
    message = "This appointment status change is not allowed."


class ProviderNotFoundException(BaseAppException):
    status_code = 404
    code = "provider_not_found"
    message = "Provider not found."
