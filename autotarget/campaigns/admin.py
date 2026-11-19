from django.contrib import admin

from .models import AdDraft, ChangeLog, Operation, Plan, PlatformObject


@admin.register(ChangeLog)
class ChangeLogAdmin(admin.ModelAdmin):
    list_display = ["created_at", "business", "action", "reason_code", "actor"]
    list_filter = ["actor", "reason_code"]


@admin.register(Operation)
class OperationAdmin(admin.ModelAdmin):
    list_display = ["created_at", "business", "service", "method", "status", "units_spent"]
    list_filter = ["status", "service"]


admin.site.register([AdDraft, Plan, PlatformObject])
