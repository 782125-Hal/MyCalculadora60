from django.urls import path

from . import views

app_name = "screener"

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("historial/", views.historial, name="historial"),
    path("corrida/<int:pk>/", views.detalle, name="detalle"),
    path("accion/<str:ticker>/", views.accion, name="accion"),
    path("ajustes/", views.ajustes, name="ajustes"),
    path("ajustes/seguimiento/", views.agregar_seguimiento, name="agregar_seguimiento"),
    path("ajustes/seguimiento/<int:pk>/quitar/", views.quitar_seguimiento, name="quitar_seguimiento"),
    path("metodologia/", views.metodologia, name="metodologia"),
]
