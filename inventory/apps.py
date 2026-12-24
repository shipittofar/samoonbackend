from django.apps import AppConfig


class InventoryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "inventory"

    def ready(self):
        from access.services import grant_scope
        from bizcore.services import authorization
        from inventory.services import access

        authorization.register("inventory", access.may)
        grant_scope.register_reach(access.may_decide_at_central)
