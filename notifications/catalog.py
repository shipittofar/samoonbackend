"""Notification types: category, priority, deep link and the text in each
site language (fa, en, ar). Text is rendered when a notification is read, in
the reader's language, from its ``data`` (``{name}`` placeholders)."""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from core.utils.timezones import localize_when

LANGUAGES = ("fa", "en", "ar")
DEFAULT_LANGUAGE = "fa"

CATEGORIES = (
    "order", "reservation", "staff", "branch", "promotion", "tenant",
    "vendor", "loyalty", "payment", "system", "audit", "review", "route",
)


@dataclass(frozen=True)
class NotificationType:
    category: str
    priority: str
    title: dict[str, str]
    message: dict[str, str]
    link_type: str = ""
    # in_app always; push for every type (the user can turn it off per
    # category); email only for the types in EMAIL_TYPES below.
    channels: tuple[str, ...] = field(default=("in_app", "push"))


ORDER_STATUS = {
    "fa": {
        "pending": "در انتظار تأیید", "accepted": "تأیید شد", "confirmed": "تأیید شد", "preparing": "در حال آماده‌سازی",
        "ready": "آماده است", "out_for_delivery": "در راه است", "delivered": "تحویل داده شد",
        "picked_up": "تحویل گرفته شد", "served": "سرو شد", "completed": "تکمیل شد", "cancelled": "لغو شد",
    },
    "en": {
        "pending": "pending", "accepted": "confirmed", "confirmed": "confirmed", "preparing": "being prepared",
        "ready": "ready", "out_for_delivery": "on its way", "delivered": "delivered",
        "picked_up": "picked up", "served": "served", "completed": "completed", "cancelled": "cancelled",
    },
    "ar": {
        "pending": "قيد الانتظار", "accepted": "تم التأكيد", "confirmed": "تم التأكيد", "preparing": "قيد التحضير",
        "ready": "جاهز", "out_for_delivery": "في الطريق", "delivered": "تم التوصيل",
        "picked_up": "تم الاستلام", "served": "تم التقديم", "completed": "مكتمل", "cancelled": "ملغى",
    },
}

TYPES: dict[str, NotificationType] = {
    # ── Orders ────────────────────────────────────────────────────────────
    "order_created": NotificationType(
        category="order", priority="high", link_type="order", channels=("in_app", "push"),
        title={"fa": "سفارش جدید", "en": "New order", "ar": "طلب جديد"},
        message={
            "fa": "سفارش جدید #{order_number} از {customer} در {branch}",
            "en": "New order #{order_number} from {customer} at {branch}",
            "ar": "طلب جديد #{order_number} من {customer} في {branch}",
        },
    ),
    "order_cancelled_by_customer": NotificationType(
        category="order", priority="high", link_type="order",
        title={"fa": "سفارش لغو شد", "en": "Order cancelled", "ar": "تم إلغاء الطلب"},
        message={
            "fa": "{customer} سفارش #{order_number} را لغو کرد",
            "en": "{customer} cancelled order #{order_number}",
            "ar": "ألغى {customer} الطلب #{order_number}",
        },
    ),
    "order_status_changed": NotificationType(
        category="order", priority="normal", link_type="order", channels=("in_app", "push"),
        title={"fa": "وضعیت سفارش", "en": "Order update", "ar": "تحديث الطلب"},
        message={
            "fa": "سفارش #{order_number} شما در {branch} {status_label}",
            "en": "Your order #{order_number} at {branch} is {status_label}",
            "ar": "طلبك #{order_number} في {branch}: {status_label}",
        },
    ),
    "order_pending_warning": NotificationType(
        category="order", priority="urgent", link_type="order",
        title={"fa": "سفارش منتظر تأیید", "en": "Order waiting", "ar": "طلب بانتظار التأكيد"},
        message={
            "fa": "سفارش #{order_number} در {branch} {minutes} دقیقه است منتظر تأیید است",
            "en": "Order #{order_number} at {branch} has been waiting {minutes} minutes for you to accept it",
            "ar": "الطلب #{order_number} في {branch} ينتظر القبول منذ {minutes} دقيقة",
        },
    ),
    "order_auto_cancelled": NotificationType(
        category="order", priority="high", link_type="order",
        title={"fa": "سفارش لغو شد", "en": "Order cancelled", "ar": "تم إلغاء الطلب"},
        message={
            "fa": "سفارش #{order_number} در {branch} چون {minutes} دقیقه تأیید نشد خودکار لغو شد",
            "en": "Order #{order_number} at {branch} was cancelled automatically: not accepted within {minutes} minutes",
            "ar": "أُلغي الطلب #{order_number} في {branch} تلقائيًا: لم يُقبل خلال {minutes} دقيقة",
        },
    ),
    "order_auto_cancelled_customer": NotificationType(
        category="order", priority="high", link_type="order",
        title={"fa": "سفارش لغو شد", "en": "Order cancelled", "ar": "تم إلغاء الطلب"},
        message={
            "fa": "{branch} سفارش #{order_number} شما را تأیید نکرد و لغو شد. اگر از کیف پول پرداخت کرده بودید، مبلغ برگشت داده شد",
            "en": "{branch} did not accept your order #{order_number}, so it was cancelled. Wallet payments are refunded",
            "ar": "لم يقبل {branch} طلبك #{order_number} فأُلغي. تُعاد المدفوعات من المحفظة",
        },
    ),
    # ── Reservations ──────────────────────────────────────────────────────
    "reservation_created": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "رزرو جدید", "en": "New reservation", "ar": "حجز جديد"},
        message={
            "fa": "{customer} برای {party_size} نفر در {branch} رزرو کرد ({when})",
            "en": "{customer} booked for {party_size} at {branch} ({when})",
            "ar": "حجز {customer} لـ {party_size} في {branch} ({when})",
        },
    ),
    "reservation_cancelled_by_customer": NotificationType(
        category="reservation", priority="normal", link_type="reservation",
        title={"fa": "رزرو لغو شد", "en": "Reservation cancelled", "ar": "تم إلغاء الحجز"},
        message={
            "fa": "{customer} رزرو {when} در {branch} را لغو کرد",
            "en": "{customer} cancelled the {when} booking at {branch}",
            "ar": "ألغى {customer} حجز {when} في {branch}",
        },
    ),
    "reservation_moved_by_customer": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "زمان رزرو عوض شد", "en": "Reservation moved", "ar": "تم تغيير موعد الحجز"},
        message={
            "fa": "{customer} رزرو {previous} در {branch} را به {when} برد",
            "en": "{customer} moved the {previous} booking at {branch} to {when}",
            "ar": "نقل {customer} حجز {previous} في {branch} إلى {when}",
        },
    ),
    "reservation_changed_by_customer": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "رزرو تغییر کرد", "en": "Reservation changed", "ar": "تم تعديل الحجز"},
        message={
            "fa": "{customer} رزرو {previous} در {branch} را تغییر داد: {when}، {party_size} نفر",
            "en": "{customer} changed the {previous} booking at {branch}: {when}, {party_size} guests",
            "ar": "عدّل {customer} حجز {previous} في {branch}: {when}، {party_size} أشخاص",
        },
    ),
    "appointment_created": NotificationType(
        category="reservation", priority="high", link_type="appointment",
        title={"fa": "نوبت تازه", "en": "New appointment", "ar": "موعد جديد"},
        message={
            "fa": "{customer}: {service} با {provider}، {when} در {branch}",
            "en": "{customer}: {service} with {provider}, {when} at {branch}",
            "ar": "{customer}: {service} مع {provider}، {when} في {branch}",
        },
    ),
    "appointment_confirmed": NotificationType(
        category="reservation", priority="normal", link_type="appointment",
        title={"fa": "نوبت تأیید شد", "en": "Appointment confirmed", "ar": "تم تأكيد الموعد"},
        message={
            "fa": "نوبت {service} شما در {branch} برای {when} تأیید شد",
            "en": "Your {service} at {branch} for {when} is confirmed",
            "ar": "تم تأكيد موعد {service} في {branch} بتاريخ {when}",
        },
    ),
    "appointment_cancelled": NotificationType(
        category="reservation", priority="high", link_type="appointment",
        title={"fa": "نوبت لغو شد", "en": "Appointment cancelled", "ar": "تم إلغاء الموعد"},
        message={
            "fa": "نوبت {service} شما در {branch} برای {when} لغو شد",
            "en": "Your {service} at {branch} for {when} was cancelled",
            "ar": "تم إلغاء موعد {service} في {branch} بتاريخ {when}",
        },
    ),
    "appointment_cancelled_by_customer": NotificationType(
        category="reservation", priority="normal", link_type="appointment",
        title={"fa": "نوبت لغو شد", "en": "Appointment cancelled", "ar": "تم إلغاء الموعد"},
        message={
            "fa": "{customer} نوبت {service} ساعت {when} در {branch} را لغو کرد",
            "en": "{customer} cancelled the {when} {service} at {branch}",
            "ar": "ألغى {customer} موعد {service} {when} في {branch}",
        },
    ),
    "appointment_moved_by_customer": NotificationType(
        category="reservation", priority="high", link_type="appointment",
        title={"fa": "زمان نوبت عوض شد", "en": "Appointment moved", "ar": "تم تغيير موعد"},
        message={
            "fa": "{customer} نوبت {service} ({previous}) در {branch} را به {when} برد",
            "en": "{customer} moved the {service} ({previous}) at {branch} to {when}",
            "ar": "نقل {customer} موعد {service} ({previous}) في {branch} إلى {when}",
        },
    ),
    "loyalty_points_earned": NotificationType(
        category="loyalty", priority="low", link_type="loyalty",
        title={"fa": "امتیاز گرفتید", "en": "Points earned", "ar": "حصلت على نقاط"},
        message={
            "fa": "{points} امتیاز در {business} گرفتید؛ موجودی: {balance}",
            "en": "You earned {points} points at {business}; balance {balance}",
            "ar": "حصلت على {points} نقطة في {business}؛ الرصيد {balance}",
        },
    ),
    "loyalty_points_expired": NotificationType(
        category="loyalty", priority="normal", link_type="loyalty",
        title={"fa": "امتیازها منقضی شد", "en": "Points expired", "ar": "انتهت صلاحية النقاط"},
        message={
            "fa": "{points} امتیاز شما در {business} به‌خاطر استفاده‌نکردن منقضی شد",
            "en": "{points} of your points at {business} expired after a long break",
            "ar": "انتهت صلاحية {points} من نقاطك في {business} بسبب عدم الاستخدام",
        },
    ),
    # ── Referrals ─────────────────────────────────────────────────────────
    "referral_joined": NotificationType(
        category="promotion", priority="low", link_type="referral",
        title={"fa": "دوستتان عضو شد", "en": "Your friend joined", "ar": "انضمّ صديقك"},
        message={
            "fa": "{friend} با کد دعوت شما عضو سامون شد. با اولین سفارشش پاداش می‌گیرید.",
            "en": "{friend} joined Samoon with your invite. You get your reward after their first order.",
            "ar": "انضمّ {friend} إلى سامون بدعوتك. ستحصل على مكافأتك بعد أول طلب له.",
        },
    ),
    "referral_rewarded": NotificationType(
        category="promotion", priority="normal", link_type="referral",
        title={"fa": "پاداش دعوت واریز شد", "en": "Invite reward paid", "ar": "تم دفع مكافأة الدعوة"},
        message={
            "fa": "{amount} {currency} بابت دعوت {friend} به کیف پول شما واریز شد.",
            "en": "{amount} {currency} for inviting {friend} was added to your wallet.",
            "ar": "أُضيف {amount} {currency} إلى محفظتك مقابل دعوة {friend}.",
        },
    ),
    "referral_welcome_rewarded": NotificationType(
        category="promotion", priority="normal", link_type="referral",
        title={"fa": "هدیهٔ خوش‌آمد واریز شد", "en": "Welcome gift paid", "ar": "تم دفع هدية الترحيب"},
        message={
            "fa": "{amount} {currency} هدیهٔ دعوت به کیف پول شما واریز شد.",
            "en": "Your {amount} {currency} invite gift was added to your wallet.",
            "ar": "أُضيفت هدية الدعوة {amount} {currency} إلى محفظتك.",
        },
    ),
    # ── Day route (only while the customer is on it) ─────────────────────
    "route_time_to_go": NotificationType(
        category="route", priority="high", link_type="route",
        title={"fa": "وقت راه افتادن است", "en": "Time to go", "ar": "حان وقت الانطلاق"},
        message={
            "fa": "برای رسیدن به {place} تا ساعت {arrive}، ساعت {leave} راه بیفتید",
            "en": "Leave at {leave} to reach {place} by {arrive}",
            "ar": "انطلق الساعة {leave} لتصل إلى {place} بحلول {arrive}",
        },
    ),
    "route_order_ready": NotificationType(
        category="route", priority="high", link_type="route",
        title={"fa": "سفارشتان آماده است", "en": "Your order is ready", "ar": "طلبك جاهز"},
        message={
            "fa": "سفارش #{order_number} در {branch} آماده است؛ سر راه امروزتان تحویل بگیرید",
            "en": "Order #{order_number} at {branch} is ready; pick it up on today's route",
            "ar": "الطلب #{order_number} في {branch} جاهز؛ استلمه في مسار اليوم",
        },
    ),
    "route_late_table": NotificationType(
        category="route", priority="high", link_type="route",
        title={"fa": "ممکن است دیر برسید", "en": "You may be late", "ar": "قد تتأخر"},
        message={
            "fa": "میز شما در {branch} ساعت {time} است و ایستگاه قبلی هنوز تمام نشده. جابه‌جایش کنید؟",
            "en": "Your table at {branch} is at {time} and the stop before it isn't done yet. Move it?",
            "ar": "طاولتك في {branch} الساعة {time} ولم تنتهِ المحطة السابقة بعد. هل تريد تغيير الموعد؟",
        },
    ),
    "route_late_appointment": NotificationType(
        category="route", priority="high", link_type="route",
        title={"fa": "ممکن است دیر برسید", "en": "You may be late", "ar": "قد تتأخر"},
        message={
            "fa": "نوبت {service} شما در {branch} ساعت {time} است و ایستگاه قبلی هنوز تمام نشده. جابه‌جایش کنید؟",
            "en": "Your {service} at {branch} is at {time} and the stop before it isn't done yet. Move it?",
            "ar": "موعد {service} في {branch} الساعة {time} ولم تنتهِ المحطة السابقة بعد. هل تريد تغيير الموعد؟",
        },
    ),
    "appointment_reminder": NotificationType(
        category="reservation", priority="high", link_type="appointment",
        title={"fa": "یادآوری نوبت", "en": "Appointment reminder", "ar": "تذكير بالموعد"},
        message={
            "fa": "نوبت {service} شما با {provider} در {branch}، {when}",
            "en": "Your {service} with {provider} at {branch}, {when}",
            "ar": "موعد {service} مع {provider} في {branch}، {when}",
        },
    ),
    "reservation_confirmed": NotificationType(
        category="reservation", priority="normal", link_type="reservation",
        title={"fa": "رزرو تأیید شد", "en": "Reservation confirmed", "ar": "تم تأكيد الحجز"},
        message={
            "fa": "رزرو شما در {branch} برای {when} تأیید شد",
            "en": "Your booking at {branch} for {when} is confirmed",
            "ar": "تم تأكيد حجزك في {branch} بتاريخ {when}",
        },
    ),
    "reservation_duration_changed": NotificationType(
        category="reservation", priority="normal", link_type="reservation",
        title={"fa": "مدت رزرو تغییر کرد", "en": "Reservation length changed", "ar": "تغيّرت مدة الحجز"},
        message={
            "fa": "رزرو شما در {branch} برای {when} حالا تا ساعت {until} است",
            "en": "Your booking at {branch} for {when} now runs until {until}",
            "ar": "حجزك في {branch} بتاريخ {when} أصبح حتى الساعة {until}",
        },
    ),
    "reservation_cancelled": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "رزرو لغو شد", "en": "Reservation cancelled", "ar": "تم إلغاء الحجز"},
        message={
            "fa": "رزرو شما در {branch} برای {when} لغو شد",
            "en": "Your booking at {branch} for {when} was cancelled",
            "ar": "تم إلغاء حجزك في {branch} بتاريخ {when}",
        },
    ),
    # ── Waitlist ──────────────────────────────────────────────────────────
    "waitlist_joined": NotificationType(
        category="reservation", priority="normal", link_type="reservation",
        title={"fa": "مهمان در لیست انتظار", "en": "New on the waitlist", "ar": "ضيف في قائمة الانتظار"},
        message={
            "fa": "{customer} برای {when} در {branch} در لیست انتظار است، {party_size} نفر",
            "en": "{customer} is waiting for {when} at {branch}, {party_size} guests",
            "ar": "{customer} في قائمة الانتظار لموعد {when} في {branch}، {party_size} أشخاص",
        },
    ),
    "waitlist_called": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "میزتان آماده است", "en": "Your table is ready", "ar": "طاولتك جاهزة"},
        message={
            "fa": "میز شما در {branch} آماده است{table_part}. لطفاً به میزبان مراجعه کنید.",
            "en": "Your table at {branch} is ready{table_part}. Please see the host.",
            "ar": "طاولتك في {branch} جاهزة{table_part}. يرجى التوجه إلى المضيف.",
        },
    ),
    "waitlist_booked": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "میز خالی شد، رزرو شدید", "en": "A table freed up for you", "ar": "توفرت طاولة لك"},
        message={
            "fa": "از لیست انتظار: رزرو شما در {branch} برای {when} تأیید شد",
            "en": "From the waitlist: your booking at {branch} for {when} is confirmed",
            "ar": "من قائمة الانتظار: تم تأكيد حجزك في {branch} بتاريخ {when}",
        },
    ),
    "reservation_reminder": NotificationType(
        category="reservation", priority="high", link_type="reservation",
        title={"fa": "یادآوری رزرو", "en": "Reservation reminder", "ar": "تذكير بالحجز"},
        message={
            "fa": "یادآوری: رزرو شما در {branch} برای {party_size} نفر، {when}",
            "en": "Reminder: your booking at {branch} for {party_size}, {when}",
            "ar": "تذكير: حجزك في {branch} لـ {party_size} أشخاص، {when}",
        },
    ),
    # ── Menu scans (AI) ───────────────────────────────────────────────────
    "menu_scan_ready": NotificationType(
        category="branch", priority="normal", link_type="menu_scan",
        title={"fa": "منوی عکس آماده بررسی است", "en": "Menu scan ready", "ar": "قائمة الصور جاهزة للمراجعة"},
        message={
            "fa": "{count} آیتم از عکس منوی {branch} خوانده شد. بررسی و تأیید کنید.",
            "en": "{count} items were read from the menu photos of {branch}. Review and confirm them.",
            "ar": "تمت قراءة {count} عنصرًا من صور قائمة {branch}. راجعها وأكّدها.",
        },
    ),
    "menu_scan_failed": NotificationType(
        category="branch", priority="normal", link_type="menu_scan",
        title={"fa": "عکس منو خوانده نشد", "en": "Menu scan failed", "ar": "تعذّرت قراءة صور القائمة"},
        message={
            "fa": "عکس منوی {branch} خوانده نشد. عکس واضح‌تری بفرستید.",
            "en": "The menu photos of {branch} could not be read. Try clearer photos.",
            "ar": "تعذّرت قراءة صور قائمة {branch}. جرّب صورًا أوضح.",
        },
    ),
    "menu_translation_ready": NotificationType(
        category="branch", priority="normal", link_type="menu_translation",
        title={"fa": "ترجمه منو آماده بررسی است", "en": "Menu translation ready", "ar": "ترجمة القائمة جاهزة للمراجعة"},
        message={
            "fa": "ترجمه منوی {branch} آماده است. بررسی و ذخیره کنید.",
            "en": "The menu translation of {branch} is ready. Review and save it.",
            "ar": "ترجمة قائمة {branch} جاهزة. راجعها واحفظها.",
        },
    ),
    "menu_translation_failed": NotificationType(
        category="branch", priority="normal", link_type="menu_translation",
        title={"fa": "ترجمه منو انجام نشد", "en": "Menu translation failed", "ar": "تعذّرت ترجمة القائمة"},
        message={
            "fa": "ترجمه منوی {branch} انجام نشد و هزینه‌اش برگشت. دوباره تلاش کنید.",
            "en": "The menu translation of {branch} failed and was refunded. Try again.",
            "ar": "تعذّرت ترجمة قائمة {branch} وأُعيدت تكلفتها. حاول مجددًا.",
        },
    ),
    # ── Reviews ───────────────────────────────────────────────────────────
    "review_created": NotificationType(
        category="review", priority="normal", link_type="review",
        title={"fa": "نظر تازه", "en": "New review", "ar": "تقييم جديد"},
        message={
            "fa": "{customer} به {place} {rating} ستاره داد: {excerpt}",
            "en": "{customer} gave {place} {rating} stars: {excerpt}",
            "ar": "منح {customer} {place} {rating} نجوم: {excerpt}",
        },
    ),
    # 1–2 stars: raised so it is seen (and answered) sooner.
    "review_low_rating": NotificationType(
        category="review", priority="high", link_type="review",
        title={"fa": "نظر کم‌امتیاز", "en": "Low rating", "ar": "تقييم منخفض"},
        message={
            "fa": "{customer} به {place} فقط {rating} ستاره داد: {excerpt}",
            "en": "{customer} gave {place} only {rating} stars: {excerpt}",
            "ar": "منح {customer} {place} {rating} نجوم فقط: {excerpt}",
        },
    ),
    "review_replied": NotificationType(
        category="review", priority="normal", link_type="tenant",
        title={"fa": "پاسخ به نظر شما", "en": "Reply to your review", "ar": "رد على تقييمك"},
        message={
            "fa": "{business} به نظر شما پاسخ داد: {excerpt}",
            "en": "{business} replied to your review: {excerpt}",
            "ar": "ردّ {business} على تقييمك: {excerpt}",
        },
    ),
    # ── Business registration ─────────────────────────────────────────────
    "business_request_created": NotificationType(
        category="tenant", priority="high", link_type="tenant",
        title={"fa": "درخواست ثبت کسب‌وکار", "en": "New business request", "ar": "طلب تسجيل نشاط"},
        message={
            "fa": "{applicant} درخواست ثبت «{business}» را فرستاد",
            "en": "{applicant} asked to register “{business}”",
            "ar": "أرسل {applicant} طلب تسجيل «{business}»",
        },
    ),
    "business_request_approved": NotificationType(
        category="tenant", priority="high", link_type="tenant", channels=("in_app", "push"),
        title={"fa": "کسب‌وکار شما تأیید شد", "en": "Your business is approved", "ar": "تمت الموافقة على نشاطك"},
        message={
            "fa": "«{business}» تأیید شد. کنسول مدیریت برای شما باز است؛ اطلاعات آن را تکمیل کنید.",
            "en": "“{business}” was approved. Your console is open — complete its details.",
            "ar": "تمت الموافقة على «{business}». لوحة الإدارة متاحة لك؛ أكمل بياناته.",
        },
    ),
    "business_request_rejected": NotificationType(
        category="tenant", priority="high", link_type="tenant",
        title={"fa": "درخواست شما رد شد", "en": "Business request declined", "ar": "تم رفض الطلب"},
        message={
            "fa": "درخواست ثبت «{business}» رد شد. {reason}",
            "en": "The request for “{business}” was declined. {reason}",
            "ar": "تم رفض طلب «{business}». {reason}",
        },
    ),
    # ── Staff ─────────────────────────────────────────────────────────────
    "staff_invited": NotificationType(
        category="staff", priority="high",
        title={"fa": "دعوت به همکاری", "en": "Team invitation", "ar": "دعوة للانضمام"},
        message={
            "fa": "«{business}» شما را به کارکنانش دعوت کرده است. از «دعوت‌های من» بپذیرید یا رد کنید.",
            "en": "“{business}” invited you to join its staff. Accept or decline it in My invitations.",
            "ar": "دعاك «{business}» للانضمام إلى فريقه. اقبل الدعوة أو ارفضها من «دعواتي».",
        },
    ),
    "staff_invite_cancelled": NotificationType(
        category="staff", priority="normal",
        title={"fa": "دعوت لغو شد", "en": "Invitation withdrawn", "ar": "تم سحب الدعوة"},
        message={
            "fa": "«{business}» دعوت همکاری را لغو کرد",
            "en": "“{business}” withdrew its staff invitation",
            "ar": "سحب «{business}» دعوة الانضمام",
        },
    ),
    "staff_invite_accepted": NotificationType(
        category="staff", priority="normal", link_type="tenant",
        title={"fa": "دعوت پذیرفته شد", "en": "Invitation accepted", "ar": "تم قبول الدعوة"},
        message={
            "fa": "{name} دعوت «{business}» را پذیرفت و به کارکنان اضافه شد",
            "en": "{name} accepted the invitation and joined “{business}”",
            "ar": "قبل {name} الدعوة وانضم إلى «{business}»",
        },
    ),
    "staff_invite_declined": NotificationType(
        category="staff", priority="normal", link_type="tenant",
        title={"fa": "دعوت رد شد", "en": "Invitation declined", "ar": "تم رفض الدعوة"},
        message={
            "fa": "{name} دعوت «{business}» را رد کرد",
            "en": "{name} declined the invitation to “{business}”",
            "ar": "رفض {name} دعوة «{business}»",
        },
    ),
    "staff_created": NotificationType(
        category="staff", priority="normal", link_type="tenant",
        title={"fa": "به تیم اضافه شدید", "en": "You joined a team", "ar": "انضممت إلى فريق"},
        message={
            "fa": "شما به کارکنان «{business}» اضافه شدید",
            "en": "You were added to the staff of “{business}”",
            "ar": "تمت إضافتك إلى فريق «{business}»",
        },
    ),
    "staff_suspended": NotificationType(
        category="staff", priority="high",
        title={"fa": "دسترسی شما معلق شد", "en": "Access suspended", "ar": "تم تعليق وصولك"},
        message={
            "fa": "دسترسی شما به «{business}» معلق شد",
            "en": "Your access to “{business}” was suspended",
            "ar": "تم تعليق وصولك إلى «{business}»",
        },
    ),
    "staff_removed": NotificationType(
        category="staff", priority="high",
        title={"fa": "از تیم حذف شدید", "en": "Removed from team", "ar": "تمت إزالتك من الفريق"},
        message={
            "fa": "شما از کارکنان «{business}» حذف شدید",
            "en": "You were removed from the staff of “{business}”",
            "ar": "تمت إزالتك من فريق «{business}»",
        },
    ),
    # ── Wallet ────────────────────────────────────────────────────────────
    "wallet_payment": NotificationType(
        category="payment", priority="normal", link_type="order",
        title={"fa": "پرداخت از کیف پول", "en": "Paid from wallet", "ar": "دفع من المحفظة"},
        message={
            "fa": "{amount} {currency} برای سفارش #{order_number} از کیف پول شما کسر شد. موجودی: {balance} {currency}",
            "en": "{amount} {currency} was paid from your wallet for order #{order_number}. Balance: {balance} {currency}",
            "ar": "تم دفع {amount} {currency} من محفظتك للطلب #{order_number}. الرصيد: {balance} {currency}",
        },
    ),
    "wallet_refund": NotificationType(
        category="payment", priority="high", link_type="order",
        title={"fa": "بازگشت وجه به کیف پول", "en": "Refund to wallet", "ar": "استرداد إلى المحفظة"},
        message={
            "fa": "{amount} {currency} بابت سفارش لغوشده‌ی #{order_number} به کیف پول شما برگشت. موجودی: {balance} {currency}",
            "en": "{amount} {currency} for cancelled order #{order_number} was returned to your wallet. Balance: {balance} {currency}",
            "ar": "أُعيد {amount} {currency} للطلب الملغى #{order_number} إلى محفظتك. الرصيد: {balance} {currency}",
        },
    ),
    "wallet_topup": NotificationType(
        category="payment", priority="normal",
        title={"fa": "کیف پول شارژ شد", "en": "Wallet topped up", "ar": "تم شحن المحفظة"},
        message={
            "fa": "{amount} {currency} به کیف پول شما اضافه شد. موجودی: {balance} {currency}",
            "en": "{amount} {currency} was added to your wallet. Balance: {balance} {currency}",
            "ar": "تمت إضافة {amount} {currency} إلى محفظتك. الرصيد: {balance} {currency}",
        },
    ),
    "wallet_adjustment": NotificationType(
        category="payment", priority="high",
        title={"fa": "تغییر موجودی کیف پول", "en": "Wallet balance changed", "ar": "تغيّر رصيد المحفظة"},
        message={
            "fa": "موجودی کیف پول شما {signed_amount} {currency} تغییر کرد ({reason}). موجودی: {balance} {currency}",
            "en": "Your wallet balance changed by {signed_amount} {currency} ({reason}). Balance: {balance} {currency}",
            "ar": "تغيّر رصيد محفظتك بمقدار {signed_amount} {currency} ({reason}). الرصيد: {balance} {currency}",
        },
    ),
    # ── Settlement with businesses ────────────────────────────────────────
    "settlement_payout_requested": NotificationType(
        category="payment", priority="high",
        title={"fa": "درخواست تسویه", "en": "Payout requested", "ar": "طلب تسوية"},
        message={
            "fa": "«{business}» درخواست تسویهٔ {amount} {currency} داد",
            "en": "“{business}” requested a payout of {amount} {currency}",
            "ar": "طلب «{business}» تسوية بمبلغ {amount} {currency}",
        },
    ),
    "settlement_account_submitted": NotificationType(
        category="payment", priority="normal",
        title={"fa": "حساب تسویهٔ جدید", "en": "New payout account", "ar": "حساب تسوية جديد"},
        message={
            "fa": "«{business}» حساب {account} را برای تسویه ثبت کرد و منتظر تأیید است",
            "en": "“{business}” added payout account {account}; it needs approval",
            "ar": "أضاف «{business}» حساب التسوية {account} وهو بانتظار الموافقة",
        },
    ),
    "settlement_account_approved": NotificationType(
        category="payment", priority="normal",
        title={"fa": "حساب تسویه تأیید شد", "en": "Payout account approved", "ar": "تمت الموافقة على حساب التسوية"},
        message={
            "fa": "حساب {account} برای تسویهٔ «{business}» تأیید شد",
            "en": "Payout account {account} for “{business}” was approved",
            "ar": "تمت الموافقة على حساب {account} لتسوية «{business}»",
        },
    ),
    "settlement_account_rejected": NotificationType(
        category="payment", priority="high",
        title={"fa": "حساب تسویه رد شد", "en": "Payout account rejected", "ar": "تم رفض حساب التسوية"},
        message={
            "fa": "حساب {account} برای «{business}» رد شد: {reason}",
            "en": "Payout account {account} for “{business}” was rejected: {reason}",
            "ar": "تم رفض حساب {account} لـ«{business}»: {reason}",
        },
    ),
    "settlement_payout_paid": NotificationType(
        category="payment", priority="high", channels=("in_app", "push"),
        title={"fa": "تسویه واریز شد", "en": "Payout sent", "ar": "تم إرسال التسوية"},
        message={
            "fa": "{amount} {currency} به {account} واریز شد. شماره پیگیری: {reference}",
            "en": "{amount} {currency} was sent to {account}. Reference: {reference}",
            "ar": "تم إرسال {amount} {currency} إلى {account}. المرجع: {reference}",
        },
    ),
    "settlement_payout_rejected": NotificationType(
        category="payment", priority="high",
        title={"fa": "درخواست تسویه رد شد", "en": "Payout rejected", "ar": "تم رفض التسوية"},
        message={
            "fa": "درخواست تسویهٔ {amount} {currency} رد شد و مبلغ به موجودی برگشت: {reason}",
            "en": "The payout of {amount} {currency} was rejected and returned to your balance: {reason}",
            "ar": "تم رفض تسوية {amount} {currency} وأعيد المبلغ إلى رصيدك: {reason}",
        },
    ),
    # ── Account security ──────────────────────────────────────────────────
    "password_changed": NotificationType(
        category="system", priority="urgent",
        title={"fa": "رمز عبور تغییر کرد", "en": "Password changed", "ar": "تم تغيير كلمة المرور"},
        message={
            "fa": "رمز عبور حساب شما تغییر کرد و از همه‌ی دستگاه‌ها خارج شدید. اگر شما نبودید، فوراً رمز را بازیابی کنید.",
            "en": "Your password was changed and all devices were signed out. If this wasn't you, reset it now.",
            "ar": "تم تغيير كلمة مرورك وتسجيل الخروج من جميع الأجهزة. إن لم تكن أنت، أعد تعيينها فوراً.",
        },
    ),
    # ── Platform health ───────────────────────────────────────────────────
    "wallet_health_problem": NotificationType(
        category="system", priority="urgent",
        title={"fa": "مشکل در دفتر کیف پول", "en": "Wallet ledger problem", "ar": "مشكلة في دفتر المحفظة"},
        message={
            "fa": "بررسی روزانه‌ی کیف پول {count} مشکل پیدا کرد. اولی: {first}. با دستور wallet_check جزئیات را ببینید.",
            "en": "The daily wallet check found {count} problem(s). First: {first}. Run wallet_check for details.",
            "ar": "وجد الفحص اليومي للمحفظة {count} مشكلة. أولها: {first}. شغّل wallet_check للتفاصيل.",
        },
    ),
}


# Data keys that hold a branch's wall-clock time ("2026-12-11 19:30" or
# "19:30"): written in the reader's calendar and digits when rendered.
TIME_KEYS = ("when", "previous", "until", "time", "leave", "arrive")


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def pick_language(raw: str | None) -> str:
    """First supported language in an Accept-Language-style string."""
    for part in (raw or "").split(","):
        code = part.split(";")[0].strip().lower()[:2]
        if code in LANGUAGES:
            return code
    return DEFAULT_LANGUAGE


# Account and money events also go out by email (when the user keeps email on
# for that category; payment and business emails are on by default).
# Server problems (monitoring.alerts): one type when it starts, "<type>_over"
# when it is gone. {subject} is the instance or the queue.
_SERVER_ALERTS = {
    "server_instance_down": (
        ("یک نسخه‌ی بک‌اند از کار افتاده", "A backend instance is down", "توقفت نسخة من الخادم الخلفي"),
        ("نسخه‌ی {subject} چند دقیقه است خبری نداده. تا وقتی نسخه‌ی دیگر سالم است سایت کار می‌کند.",
         "Instance {subject} has been silent for a few minutes. The site keeps working while the other one is healthy.",
         "النسخة {subject} لا تستجيب منذ دقائق. يستمر الموقع بالعمل ما دامت النسخة الأخرى سليمة."),
    ),
    "server_worker_down": (
        ("کارهای پس‌زمینه متوقف شده", "Background jobs have stopped", "توقفت المهام الخلفية"),
        ("هیچ worker روی صف {subject} جواب نمی‌دهد. کارهای این صف منتظر می‌مانند.",
         "No worker answers on the {subject} queue. Its jobs are waiting.",
         "لا يوجد عامل يستجيب في الطابور {subject}. مهامه في الانتظار."),
    ),
    "server_collector_down": (
        ("زمان‌بند کارها متوقف شده", "Scheduled jobs have stopped", "توقفت المهام المجدولة"),
        ("چند دقیقه است آمار سرور جمع نشده. احتمالاً celery یا celery-beat از کار افتاده؛ یادآوری‌ها و کارهای زمان‌دار هم انجام نمی‌شوند.",
         "Server numbers have not been collected for minutes. celery or celery-beat is probably down, so reminders and timed jobs are not running either.",
         "لم تُجمع أرقام الخادم منذ دقائق. على الأرجح توقف celery أو celery-beat، فلا تعمل التذكيرات والمهام المجدولة."),
    ),
    "server_disk_full": (
        ("دیسک سرور رو به پر شدن است", "The server's disk is filling up", "قرص الخادم يوشك على الامتلاء"),
        ("{percent}٪ دیسک پر است. اگر پر شود دیتابیس از کار می‌افتد.",
         "{percent}% of the disk is used. The database stops when it is full.",
         "امتلأ {percent}٪ من القرص. تتوقف قاعدة البيانات عند امتلائه."),
    ),
    "server_memory_high": (
        ("حافظه‌ی سرور تقریباً پر است", "The server is almost out of memory", "ذاكرة الخادم شبه ممتلئة"),
        ("{percent}٪ حافظه در حال استفاده است.", "{percent}% of the memory is in use.", "{percent}٪ من الذاكرة قيد الاستخدام."),
    ),
    "server_cpu_high": (
        ("پردازنده‌ی سرور زیر فشار است", "The server's CPU is overloaded", "معالج الخادم تحت الضغط"),
        ("ده دقیقه است پردازنده بالای ۹۰٪ است (الان {percent}٪).",
         "The CPU has been above 90% for ten minutes (now {percent}%).",
         "المعالج فوق 90٪ منذ عشر دقائق (الآن {percent}٪)."),
    ),
    "server_db_connections_high": (
        ("اتصال‌های دیتابیس رو به اتمام است", "Database connections are running out", "اتصالات قاعدة البيانات توشك على النفاد"),
        ("{percent}٪ اتصال‌های مجاز دیتابیس استفاده شده.", "{percent}% of the allowed database connections are in use.",
         "{percent}٪ من اتصالات قاعدة البيانات المسموحة مستخدمة."),
    ),
    "server_queue_long": (
        ("کارهای پس‌زمینه جمع شده‌اند", "Background jobs are piling up", "تتراكم المهام الخلفية"),
        ("{count} کار در صف {subject} منتظر است.", "{count} jobs are waiting on the {subject} queue.",
         "{count} مهمة تنتظر في الطابور {subject}."),
    ),
    "server_errors_high": (
        ("خطاهای سایت زیاد شده", "The site is returning many errors", "الموقع يعيد أخطاء كثيرة"),
        ("در ۵ دقیقه‌ی اخیر {percent}٪ درخواست‌ها ({count} درخواست) با خطای سرور تمام شده‌اند.",
         "In the last 5 minutes {percent}% of requests ({count}) ended in a server error.",
         "في آخر 5 دقائق انتهى {percent}٪ من الطلبات ({count}) بخطأ في الخادم."),
    ),
}


def _texts(fa: str, en: str, ar: str) -> dict[str, str]:
    return {"fa": fa, "en": en, "ar": ar}


for _name, (_title, _message) in _SERVER_ALERTS.items():
    TYPES[_name] = NotificationType(
        category="system", priority="urgent", title=_texts(*_title), message=_texts(*_message),
    )
    TYPES[f"{_name}_over"] = NotificationType(
        category="system", priority="normal",
        title=_texts(f"برطرف شد: {_title[0]}", f"Solved: {_title[1]}", f"حُلّت: {_title[2]}"),
        message=_texts("این مشکل دیگر دیده نمی‌شود.", "This problem is no longer seen.", "لم تعد هذه المشكلة ظاهرة."),
    )

EMAIL_TYPES = {
    "business_request_approved", "business_request_rejected",
    "wallet_refund", "wallet_topup", "wallet_adjustment",
    "settlement_account_approved", "settlement_account_rejected",
    "settlement_payout_paid", "settlement_payout_rejected",
    "password_changed", "wallet_health_problem",
    *_SERVER_ALERTS,
}
for _name in EMAIL_TYPES:
    TYPES[_name] = replace(TYPES[_name], channels=("in_app", "push", "email"))


def render(type_: str, data: dict, language: str) -> tuple[str, str]:
    spec = TYPES.get(type_)
    if spec is None:
        return type_, ""
    lang = language if language in LANGUAGES else DEFAULT_LANGUAGE
    values = _SafeDict({k: v for k, v in (data or {}).items() if isinstance(v, (str, int, float))})
    status = (data or {}).get("status")
    if status:
        values["status_label"] = ORDER_STATUS.get(lang, {}).get(status, status)
    for key in TIME_KEYS:
        if isinstance(values.get(key), str):
            values[key] = localize_when(values[key], lang)
    title = spec.title.get(lang) or spec.title["en"]
    message = (spec.message.get(lang) or spec.message["en"]).format_map(values)
    return title, " ".join(message.split())
