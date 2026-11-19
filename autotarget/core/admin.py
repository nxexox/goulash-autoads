from django.contrib import admin

from .models import ApiCache


@admin.register(ApiCache)
class ApiCacheAdmin(admin.ModelAdmin):
    list_display = ["kind", "key", "created_at", "expires_at"]
    list_filter = ["kind"]
