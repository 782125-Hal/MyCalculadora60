from django import template

register = template.Library()


@register.filter
def num(valor, decimales=1):
    """Número con separador de miles; «—» si no hay dato."""
    if valor is None or valor == "":
        return "—"
    try:
        return f"{float(valor):,.{int(decimales)}f}"
    except (TypeError, ValueError):
        return "—"
