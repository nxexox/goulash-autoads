from django.contrib import admin

from .models import Cluster, NegativeKeyword, Query


@admin.register(Query)
class QueryAdmin(admin.ModelAdmin):
    list_display = ["phrase", "business", "frequency", "label", "cluster", "is_enabled"]
    list_filter = ["label", "is_enabled"]
    search_fields = ["phrase"]


admin.site.register([Cluster, NegativeKeyword])
