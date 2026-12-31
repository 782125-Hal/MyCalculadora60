from django.contrib import admin

from .models import AccionSeguimiento, ConfiguracionScreener, CorridaScreener, ExcepcionTope

admin.site.register(AccionSeguimiento)
admin.site.register(ConfiguracionScreener)
admin.site.register(CorridaScreener)
admin.site.register(ExcepcionTope)
