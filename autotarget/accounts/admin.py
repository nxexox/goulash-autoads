from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import AdAccount, User

admin.site.register(User, UserAdmin)


@admin.register(AdAccount)
class AdAccountAdmin(admin.ModelAdmin):
    list_display = ["login", "user", "connected_at"]
    exclude = ["access_token", "refresh_token"]  # never show tokens, even encrypted
