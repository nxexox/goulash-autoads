from django.contrib import admin

from .models import Business, Profile, Source, StepRun


@admin.register(Business)
class BusinessAdmin(admin.ModelAdmin):
    list_display = ["__str__", "user", "stage", "is_demo", "updated_at"]
    list_filter = ["stage", "is_demo"]


@admin.register(StepRun)
class StepRunAdmin(admin.ModelAdmin):
    list_display = ["business", "step", "status", "started_at", "finished_at"]
    list_filter = ["step", "status"]


admin.site.register([Profile, Source])
