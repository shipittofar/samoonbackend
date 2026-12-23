from django.apps import AppConfig


class InventoryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "inventory"

    def ready(self):
        from bizcore.services import authorization
        from inventory.services import access

        authorization.register("inventory", access.may)
