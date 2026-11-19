from django.contrib import admin

from .models import Goal, Sale, StatsDaily

admin.site.register([Goal, Sale, StatsDaily])
