"""Ajustes acordados el 2026-12-07 para el préstamo #10 (Marco Marquez).

Idempotente: se puede correr varias veces sin duplicar el enganche.
Requiere la migración 0014. Respaldar la base antes de correrlo.

Uso: DATABASE_URL=... python manage.py shell < scripts/ajuste_marco.py
"""
from datetime import date
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from prestamos.models import Prestamo, Movimiento, registrar_auditoria

HOY = timezone.localdate()

antes = {p.pk: p.saldo_actual for p in Prestamo.objects.all()}

with transaction.atomic():
    p = Prestamo.objects.select_for_update().get(pk=10, nombre_cliente='Marco Marquez')
    p.fecha_inicio = date(2024, 1, 28)
    p.tipo_interes = Prestamo.TIPO_INTERES_COMPUESTO
    p.orden_aplicacion = Prestamo.ORDEN_INTERESES_PRIMERO
    p.plazo_meses = 33
    p.save()
    if not p.movimientos.filter(tipo='enganche').exists():
        Movimiento.objects.create(prestamo=p, fecha=date(2024, 1, 28), monto=Decimal('25500.00'),
                                  tipo='enganche', descripcion='Enganche')
    # Pagos en dólares acreditados como 13,000: el tipo de cambio es el implícito.
    for pk, fecha, dolares in [(18774, date(2026, 11, 24), Decimal('620.00')),
                               (325, date(2026, 5, 25), Decimal('742.00'))]:
        usd = p.movimientos.get(pk=pk, fecha=fecha, monto=Decimal('13000.00'))
        usd.moneda, usd.monto_divisa = 'USD', dolares
        usd.tipo_cambio = (usd.monto / dolares).quantize(Decimal('0.000001'))
        usd.save()
        print(f"#{pk}: {dolares} USD × {usd.tipo_cambio} = {usd.monto}")
    registrar_auditoria(None, 'editar', 'Prestamo', p.pk,
                        'Ajuste acordado: corte 28, compuesto, intereses primero, '
                        'enganche 25,500, plazo 33, pagos USD #18774 (620) y #325 (742)')

    for q in Prestamo.objects.all():
        q.actualizar_saldo(HOY)

for q in Prestamo.objects.order_by('pk'):
    print(f"{q.pk:>4} {q.nombre_cliente[:28]:28} {q.rol:9} antes {antes[q.pk]:>12,.2f}  despues {q.saldo_actual:>12,.2f}  {q.tipo_interes}/{q.orden_aplicacion}")
