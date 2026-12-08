"""
prestamos/calculator.py

Centralized, pure financial calculation functions using Decimal for precision.
All loan amortization, payment and term calculations live here.

Used by:
- Prestamo.get_amortizacion (model)
- CalculadoraView and related forms
- PrestamoViewSet.calcular (API)
"""

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, ROUND_UP
from dateutil.relativedelta import relativedelta
from datetime import date
from typing import Literal, Optional, List, Dict, Any

from django.utils import timezone

PeriodType = Literal['mensual', 'semanal']
LoanMode = Literal['fixed_term', 'fixed_payment']


def get_period_rate_and_delta(tasa_anual: Decimal, tipo_pago: str) -> tuple[relativedelta, Decimal]:
    """Return (time delta per period, interest rate per period).
    Shared helper used by amortization schedule and saldo updater.
    """
    tasa = Decimal(str(tasa_anual)) / Decimal('100')
    if tipo_pago == 'semanal':
        return relativedelta(weeks=1), tasa / Decimal('52')
    # default mensual
    return relativedelta(months=1), tasa / Decimal('12')


def _get_delta_and_period_rate(tasa_anual: Decimal, tipo_pago: str) -> tuple[relativedelta, Decimal]:
    """Backward-compatible alias."""
    return get_period_rate_and_delta(tasa_anual, tipo_pago)


def quantize_money(value: Decimal) -> Decimal:
    """Round to 2 decimal places using banker's rounding (common for money)."""
    return value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def quantize_payment(value: Decimal) -> Decimal:
    """Redondea una CUOTA hacia arriba, al centavo.

    A diferencia de los importes ya devengados (intereses, capital, saldo), que
    usan quantize_money, la cuota es una cantidad a pagar en el futuro y
    redondearla hacia abajo la deja insuficiente: al cabo de n períodos faltan
    centavos y el préstamo no liquida dentro del plazo pactado. ROUND_UP hace
    que el último pago quede ligeramente menor en vez de dejar un residuo.
    """
    return value.quantize(Decimal('0.01'), rounding=ROUND_UP)


def calculate_payment_for_term(
    monto: Decimal,
    tasa_anual: Decimal,
    plazo: int,
    tipo_pago: str = 'mensual'
) -> Decimal:
    """
    Calcula el pago periódico fijo necesario para liquidar el préstamo en 'plazo' periodos
    (sistema francés / cuota constante). Equivale al modo 'fixed_term'.
    """
    if plazo <= 0:
        return Decimal('0.00')
    balance = Decimal(str(monto))
    _, tasa_periodo = _get_delta_and_period_rate(tasa_anual, tipo_pago)

    if tasa_periodo == 0:
        pago = balance / Decimal(plazo)
    else:
        tmp = (Decimal(1) + tasa_periodo) ** plazo
        pago = balance * tasa_periodo * tmp / (tmp - Decimal(1))

    return quantize_payment(pago)


def calculate_term_for_payment(
    monto: Decimal,
    tasa_anual: Decimal,
    pago_deseado: Decimal,
    tipo_pago: str = 'mensual'
) -> int:
    """
    Calcula el número de periodos necesarios para liquidar el préstamo
    con un pago periódico fijo dado. Equivale al modo 'fixed_payment'.
    Devuelve el plazo redondeado hacia arriba.
    """
    balance = Decimal(str(monto))
    pago = Decimal(str(pago_deseado))
    _, tasa_periodo = _get_delta_and_period_rate(tasa_anual, tipo_pago)

    if tasa_periodo == 0:
        if pago <= 0:
            return 0
        return int((balance / pago).to_integral_value(rounding=ROUND_HALF_UP))

    interes_periodo = balance * tasa_periodo
    if pago <= interes_periodo:
        # Pago insuficiente para cubrir intereses → no se liquida nunca
        raise ValueError("El pago periódico es insuficiente para cubrir los intereses.")

    # Term estimation uses float + math.log (result is an integer number of periods;
    # the payment amounts themselves remain fully Decimal-precise in the schedule).
    import math
    n_float = math.log(float(pago) / float(pago - interes_periodo)) / math.log(1 + float(tasa_periodo))
    return math.ceil(n_float)


def build_amortization_schedule(
    monto: Decimal,
    tasa_anual: Decimal,
    modo: str,
    tipo_pago: str = 'mensual',
    plazo: Optional[int] = None,
    pago_fijo: Optional[Decimal] = None,
    fecha_inicio: Optional[date] = None,
) -> List[Dict[str, Any]]:
    """
    Genera la tabla de amortización completa.

    Devuelve lista de dicts con las claves esperadas por templates y serializers:
        periodo, fecha, pago, interes, capital, saldo

    Los valores numéricos se devuelven como float (para compatibilidad con el código existente).
    Todo el cálculo interno usa Decimal.
    """
    if fecha_inicio is None:
        fecha_inicio = timezone.localdate()

    balance = Decimal(str(monto))
    delta, tasa_periodo = _get_delta_and_period_rate(tasa_anual, tipo_pago)
    fecha = fecha_inicio + delta
    amortizacion: List[Dict[str, Any]] = []
    periodo = 1

    if modo == 'fixed_term':
        if plazo is None or plazo <= 0:
            return []
        # Calcular pago teórico (cuota). Mismo redondeo que
        # calculate_payment_for_term, o la tabla mostraría una cuota distinta
        # de la que se registró en el préstamo.
        if tasa_periodo == 0:
            pago = balance / Decimal(plazo)
        else:
            tmp = (Decimal(1) + tasa_periodo) ** plazo
            pago = balance * tasa_periodo * tmp / (tmp - Decimal(1))
        pago = quantize_payment(pago)

        max_iter = plazo + 5  # safety
        while periodo <= plazo and balance > 0 and periodo < max_iter:
            intereses = quantize_money(balance * tasa_periodo)
            capital = pago - intereses
            current_pago = pago
            if capital > balance:
                capital = balance
                current_pago = quantize_money(intereses + capital)
            balance = quantize_money(balance - capital)

            amortizacion.append({
                'periodo': periodo,
                'fecha': fecha,
                'pago': float(current_pago),
                'interes': float(intereses),
                'capital': float(capital),
                'saldo': float(balance),
            })
            fecha += delta
            periodo += 1

    elif modo == 'fixed_payment':
        if pago_fijo is None or pago_fijo <= 0:
            return []
        pago_fixed = quantize_money(Decimal(str(pago_fijo)))
        max_periodos = 10000  # original safety limit

        # Si la cuota no cubre el interés del saldo, el balance crece y el
        # redondeo termina por tronar. No hay tabla que liquidar.
        if tasa_periodo > 0 and pago_fixed <= quantize_money(balance * tasa_periodo):
            return []

        while balance > 0 and periodo <= max_periodos:
            intereses = quantize_money(balance * tasa_periodo)
            capital = pago_fixed - intereses
            if capital < 0:
                break
            current_pago = pago_fixed
            if capital >= 0:
                if capital > balance:
                    capital = balance
                    current_pago = quantize_money(intereses + capital)
            # if capital < 0, balance will grow (intereses > pago)
            balance = quantize_money(max(balance - capital, Decimal('0.00')))

            amortizacion.append({
                'periodo': periodo,
                'fecha': fecha,
                'pago': float(current_pago),
                'interes': float(intereses),
                'capital': float(capital if capital > 0 else Decimal('0.00')),
                'saldo': float(balance),
            })
            if balance <= 0:
                break
            fecha += delta
            periodo += 1

    return amortizacion


def proyectar_cuota_cubierta(
    monto: Decimal,
    tasa_anual: Decimal,
    tipo_pago: str = 'mensual',
    pago_fijo: Optional[Decimal] = None,
    fecha_inicio: Optional[date] = None,
    max_periodos: int = 10400,
) -> List[Dict[str, Any]]:
    """Plan si la cuota se cubre en cada corte.

    Misma regla que ``Prestamo.actualizar_saldo``: cubrir la cuota no genera
    interés y el saldo baja por el abono. El último corte paga solo lo que
    queda. No escribe en la base. Los importes salen como Decimal.
    """
    if pago_fijo is None or Decimal(str(pago_fijo)) <= 0:
        return []
    if fecha_inicio is None:
        fecha_inicio = timezone.localdate()

    balance = Decimal(str(monto))
    if balance <= 0:
        return []

    pago = quantize_money(Decimal(str(pago_fijo)))
    delta, _tasa_periodo = get_period_rate_and_delta(tasa_anual, tipo_pago)
    filas: List[Dict[str, Any]] = []
    periodo = 1

    while balance > 0 and periodo <= max_periodos:
        fecha = fecha_de_corte(fecha_inicio, delta, periodo)
        abono = quantize_money(pago if pago < balance else balance)
        balance = quantize_money(balance - abono)
        filas.append({
            'periodo': periodo,
            'fecha': fecha,
            'pago': abono,
            'interes': Decimal('0.00'),
            'capital': abono,
            'saldo': balance,
        })
        periodo += 1
    return filas


TIPO_INTERES_SIMPLE = 'simple'
TIPO_INTERES_COMPUESTO = 'compuesto'
ORDEN_INTERESES_PRIMERO = 'intereses_primero'
ORDEN_CAPITAL_PRIMERO = 'capital_primero'

# Movimientos que bajan el capital sin ser mensualidad.
TIPOS_ENGANCHE = ('enganche',)


def fecha_de_corte(fecha_inicio: date, delta: relativedelta, periodo: int) -> date:
    """Fecha del corte número ``periodo`` contada siempre desde el inicio.

    Sumar un mes al corte anterior arrastra el día: desde el 29 de enero se
    pasa al 29 de febrero, al 28 de febrero del año siguiente, y de ahí en
    adelante el 28 para siempre. Contar desde el inicio conserva el día pactado.
    """
    return fecha_inicio + delta * periodo


def _num_cuotas(monto: Decimal, cuota: Decimal, redondeo) -> int:
    """Cuántas cuotas caben en ``monto``. Decimal // trunca hacia cero, así
    que el redondeo se pide explícito."""
    return int((monto / cuota).to_integral_value(rounding=redondeo))


def _cuotas_cubiertas(antes: Decimal, despues: Decimal, cuota: Decimal) -> str:
    """Cuotas que toca un abono a capital, numeradas desde 1 (FIFO)."""
    if cuota <= 0 or despues <= antes:
        return ''
    desde = _num_cuotas(antes, cuota, ROUND_FLOOR) + 1
    hasta = _num_cuotas(despues, cuota, ROUND_CEILING)
    return f'cuota {desde}' if desde == hasta else f'cuotas {desde}–{hasta}'


def conciliar(
    monto_original: Decimal,
    tasa_anual: Decimal,
    tipo_pago: str,
    pago_fijo: Optional[Decimal],
    fecha_inicio: date,
    movimientos,
    hasta: date,
    tipo_interes: str = TIPO_INTERES_SIMPLE,
    orden_aplicacion: str = ORDEN_INTERESES_PRIMERO,
    max_periodos: int = 10400,
) -> Dict[str, Any]:
    """Simula el crédito corte por corte hasta ``hasta``. No escribe en la base.

    Es la única fuente de verdad del saldo, de los cargos de interés y del
    reporte de conciliación: ``Prestamo.actualizar_saldo`` persiste lo que
    devuelve y la vista de conciliación lo muestra tal cual.

    Reglas:

    - ``monto_original`` es el precio. Los enganches (y cualquier pago con
      fecha igual o anterior al inicio) lo reducen antes del primer corte; lo
      que queda es lo financiado.
    - La cuota del corte ``k`` vence en ``fecha_inicio + k períodos``. Lo
      exigido acumulado es ``min(k × cuota, financiado)``: la última cuota es
      sólo lo que falta y después de ella no vence nada más.
    - Atraso = exigido acumulado − capital pagado. Como se compara contra el
      acumulado, cada abono a capital salda la cuota vencida más antigua.
    - Interés del corte = atraso vencido × tasa del período (simple), donde el
      atraso vencido excluye la cuota que vence en ese mismo corte: una cuota
      empieza a generar interés en el corte siguiente a su vencimiento.
      Compuesto suma a la base los intereses que siguen sin pagarse.
    - Cada pago se reparte según ``orden_aplicacion``:
        intereses_primero: intereses pendientes y luego capital.
        capital_primero:   cuotas exigibles, luego intereses, luego capital.
      Lo que sobra tras liquidar todo queda como excedente (saldo a favor).

    ``movimientos`` son objetos con ``fecha``, ``monto``, ``tipo`` y ``pk``.
    Los ``interes_cargo`` se ignoran: aquí se generan.
    """
    delta, tasa_periodo = get_period_rate_and_delta(tasa_anual, tipo_pago)
    cuota = quantize_money(Decimal(str(pago_fijo))) if pago_fijo else Decimal('0.00')
    compuesto = tipo_interes == TIPO_INTERES_COMPUESTO
    cero = Decimal('0.00')

    movs = sorted(
        (m for m in movimientos if m.tipo != 'interes_cargo' and m.fecha <= hasta),
        key=lambda m: (m.fecha, m.pk or 0),
    )

    precio = Decimal(str(monto_original))
    financiado = precio
    enganche = cero
    incrementos = cero
    mensualidades = cero
    num_mensualidades = 0
    capital_pagado = cero
    intereses_pendientes = cero
    intereses_devengados = cero
    intereses_pagados = cero
    excedente = cero

    aplicaciones: Dict[Any, Dict[str, Any]] = {}
    cargos: List[Dict[str, Any]] = []
    filas: List[Dict[str, Any]] = []

    def exigido(periodo: int) -> Decimal:
        return max(min(cuota * periodo, financiado), cero)

    def aplicar(mov, periodo_en_curso: int) -> Dict[str, Decimal]:
        nonlocal financiado, enganche, incrementos, mensualidades, num_mensualidades
        nonlocal capital_pagado, intereses_pendientes, intereses_pagados, excedente
        monto = Decimal(mov.monto)

        if mov.tipo == 'incremento_capital':
            financiado += monto
            incrementos += monto
            return {'capital': cero, 'intereses': cero}

        es_enganche = mov.tipo in TIPOS_ENGANCHE or mov.fecha <= fecha_inicio
        if es_enganche:
            financiado -= monto
            enganche += monto
            aplicaciones[mov.pk] = {
                'capital': monto, 'intereses': cero, 'excedente': cero,
                'detalle': 'Enganche: reduce el monto financiado',
            }
            return {'capital': monto, 'intereses': cero}

        if mov.tipo != 'pago':
            return {'capital': cero, 'intereses': cero}

        mensualidades += monto
        num_mensualidades += 1
        restante = monto
        a_capital = cero
        a_intereses = cero
        antes = capital_pagado

        if orden_aplicacion == ORDEN_CAPITAL_PRIMERO:
            vencido = max(exigido(periodo_en_curso) - capital_pagado, cero)
            a_capital = min(restante, vencido)
            restante -= a_capital
            capital_pagado += a_capital

        a_intereses = min(restante, intereses_pendientes)
        restante -= a_intereses
        intereses_pendientes -= a_intereses
        intereses_pagados += a_intereses

        resto_capital = min(restante, max(financiado - capital_pagado, cero))
        restante -= resto_capital
        capital_pagado += resto_capital
        a_capital += resto_capital
        excedente += restante

        partes = []
        if a_intereses > 0:
            partes.append(f'intereses {a_intereses:,.2f}')
        if a_capital > 0:
            cubiertas = _cuotas_cubiertas(antes, capital_pagado, cuota)
            partes.append(f'capital {a_capital:,.2f}' + (f' ({cubiertas})' if cubiertas else ''))
        if restante > 0:
            partes.append(f'excedente {restante:,.2f}')
        aplicaciones[mov.pk] = {
            'capital': a_capital, 'intereses': a_intereses, 'excedente': restante,
            'detalle': ' · '.join(partes).capitalize(),
        }
        return {'capital': a_capital, 'intereses': a_intereses}

    i = 0
    # Movimientos del día de inicio o anteriores: enganche y capital adicional
    # pactado antes del primer corte.
    while i < len(movs) and movs[i].fecha <= fecha_inicio:
        aplicar(movs[i], 1)
        i += 1

    periodo = 0
    while periodo < max_periodos:
        corte = fecha_de_corte(fecha_inicio, delta, periodo + 1)
        if corte > hasta:
            break
        periodo += 1
        exigido_previo = exigido(periodo - 1)

        pagos_mes = cero
        num_pagos_mes = 0
        capital_mes = cero
        intereses_mes = cero
        while i < len(movs) and movs[i].fecha <= corte:
            mov = movs[i]
            aplicado = aplicar(mov, periodo)
            if mov.tipo == 'pago':
                pagos_mes += Decimal(mov.monto)
                num_pagos_mes += 1
            capital_mes += aplicado['capital']
            intereses_mes += aplicado['intereses']
            i += 1

        exigido_k = exigido(periodo)
        atraso = max(exigido_k - capital_pagado, cero)
        # La cuota que vence hoy no genera interés hasta el próximo corte.
        atraso_vencido = max(exigido_previo - capital_pagado, cero)
        base = atraso_vencido + (intereses_pendientes if compuesto else cero)
        interes = quantize_money(base * tasa_periodo) if base > 0 else cero
        if interes > 0:
            intereses_pendientes += interes
            intereses_devengados += interes
            if compuesto:
                descripcion = (
                    f'Interés sobre {base:.2f} (atraso {atraso_vencido:.2f} '
                    f'+ intereses pendientes {base - atraso_vencido:.2f})'
                )
            else:
                descripcion = f'Interés simple sobre atraso de {atraso_vencido:.2f}'
            cargos.append({'fecha': corte, 'monto': interes, 'descripcion': descripcion})

        filas.append({
            'periodo': periodo,
            'fecha': corte,
            'cuota': max(exigido_k - exigido_previo, cero),
            'exigido': exigido_k,
            'pagos': pagos_mes,
            'num_pagos': num_pagos_mes,
            'aplicado_capital': capital_mes,
            'aplicado_intereses': intereses_mes,
            'capital_pagado': capital_pagado,
            'atraso': atraso,
            'interes': interes,
            'intereses_pendientes': intereses_pendientes,
            'saldo_capital': max(financiado - capital_pagado, cero),
        })

    # Pagos después del último corte: pertenecen al período que sigue.
    while i < len(movs):
        aplicar(movs[i], periodo + 1)
        i += 1

    saldo_capital = max(financiado - capital_pagado, cero)
    exigido_hoy = exigido(periodo)
    if cuota > 0:
        cuotas_vencidas = _num_cuotas(exigido_hoy, cuota, ROUND_CEILING)
        cuotas_cubiertas = (cuotas_vencidas if capital_pagado >= exigido_hoy
                            else _num_cuotas(capital_pagado, cuota, ROUND_FLOOR))
    else:
        cuotas_vencidas = cuotas_cubiertas = 0

    resumen = {
        'precio': precio,
        'enganche': enganche,
        'incrementos': incrementos,
        'financiado': financiado,
        'mensualidades': mensualidades,
        'num_mensualidades': num_mensualidades,
        'total_pagado': enganche + mensualidades,
        'capital_pagado': capital_pagado,
        'saldo_capital': saldo_capital,
        'intereses_devengados': intereses_devengados,
        'intereses_pagados': intereses_pagados,
        'intereses_pendientes': intereses_pendientes,
        'saldo_total': saldo_capital + intereses_pendientes,
        'excedente': excedente,
        'cuotas_vencidas': cuotas_vencidas,
        'cuotas_atrasadas': cuotas_vencidas - cuotas_cubiertas,
        'atraso': max(exigido_hoy - capital_pagado, cero),
        'periodos': periodo,
    }
    return {'filas': filas, 'aplicaciones': aplicaciones, 'cargos': cargos, 'resumen': resumen}


# Convenience re-exports used by views / API for the "what-if" calculator
def calculate_loan_payment(monto: Decimal, tasa: Decimal, plazo: int, tipo_pago: str = 'mensual') -> Decimal:
    """Wrapper for the calculator form 'pago' mode."""
    return calculate_payment_for_term(monto, tasa, plazo, tipo_pago)


def calculate_loan_term(monto: Decimal, tasa: Decimal, pago: Decimal, tipo_pago: str = 'mensual') -> int:
    """Wrapper for the calculator form 'plazo' mode."""
    return calculate_term_for_payment(monto, tasa, pago, tipo_pago)
