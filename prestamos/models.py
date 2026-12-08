"""
Prestamos models.

Core business models:
- Cliente
- Prestamo (con dos modos: fixed_term / fixed_payment y frecuencia mensual/semanal)
- Movimiento (pagos, incrementos de capital, y cargos automáticos de interés)

La lógica de amortización pura vive en prestamos/calculator.py.
actualizar_saldo() es intencionalmente stateful (recalcula y persiste cargos de mora).
"""

import datetime  # Import corregido para datetime.date.today
import logging
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Tope compartido por el contador de períodos y por el ciclo que escribe
# cargos. Sin él, una fecha_inicio de año 0001 cuelga la vista y llena la base.
TOPE_PERIODOS = 10400


class Cliente(models.Model):
    """
    Modelo para representar a un cliente que solicita un préstamo.
    """
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='clientes',
        help_text='Usuario propietario. Aísla la PII del cliente entre cuentas.'
    )
    nombre = models.CharField(max_length=100)
    telefono = models.CharField(max_length=15, blank=True)

    def __str__(self):
        return self.nombre

class Prestamo(models.Model):
    """
    Una obligación con tabla de amortización. El campo `rol` distingue los dos
    sentidos del dinero sin duplicar la lógica financiera:

      - 'prestamo': dinero que yo presté y me deben (el caso original).
      - 'deuda':    dinero que yo debo por una compra a plazos (casa, terreno,
                    auto). Los movimientos de tipo 'pago' son entonces pagos
                    que yo realicé al acreedor.

    En ambos casos el saldo baja con los pagos y sube con los cargos de los
    períodos no cubiertos, así que `actualizar_saldo` y `get_amortizacion`
    sirven igual. Una deuda sin intereses es `tasa_interes_anual = 0`.
    """
    ROL_PRESTAMO = 'prestamo'
    ROL_DEUDA = 'deuda'
    ROL_CHOICES = [
        (ROL_PRESTAMO, 'Préstamo otorgado (me deben)'),
        (ROL_DEUDA, 'Deuda propia (yo debo)'),
    ]

    rol = models.CharField(max_length=10, choices=ROL_CHOICES, default=ROL_PRESTAMO)
    concepto = models.CharField(
        max_length=200, blank=True,
        help_text='Qué se compró o para qué fue el dinero. Ej: "Terreno en Misiones".'
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='prestamos',
        help_text='Usuario propietario del préstamo. Aísla los datos entre cuentas.'
    )
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, null=True,
                                blank=True)  # Relación opcional con Cliente
    nombre_cliente = models.CharField(max_length=200,
                                      default='Cliente Anónimo')  # Campo agregado/corrección con default para migración
    telefono = models.CharField(max_length=20, blank=True)
    monto_original = models.DecimalField(max_digits=15, decimal_places=2)
    tasa_interes_anual = models.DecimalField(max_digits=5, decimal_places=2)
    tipo_pago = models.CharField(max_length=20, default='mensual')
    fecha_inicio = models.DateField(default=timezone.localdate)
    saldo_actual = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    pago_mensual = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    plazo_meses = models.IntegerField(null=True, blank=True)
    activo = models.BooleanField(default=True)
    ultimo_pago = models.DateField(null=True, blank=True)
    modo = models.CharField(
        max_length=20,
        choices=[('fixed_term', 'Fixed Term'), ('fixed_payment', 'Fixed Payment')],
        default='fixed_payment'
    )
    TIPO_INTERES_SIMPLE = 'simple'
    TIPO_INTERES_COMPUESTO = 'compuesto'
    TIPO_INTERES_CHOICES = [
        (TIPO_INTERES_SIMPLE, 'Simple sobre cuotas vencidas'),
        (TIPO_INTERES_COMPUESTO, 'Compuesto (capitaliza intereses no pagados)'),
    ]
    tipo_interes = models.CharField(
        max_length=10, choices=TIPO_INTERES_CHOICES, default=TIPO_INTERES_SIMPLE,
        verbose_name='Interés moratorio',
        help_text=(
            'Simple: cada corte devenga sólo sobre las cuotas vencidas sin pagar. '
            'Compuesto: además devenga sobre los intereses que siguen sin pagarse.'
        ),
    )
    ORDEN_INTERESES_PRIMERO = 'intereses_primero'
    ORDEN_CAPITAL_PRIMERO = 'capital_primero'
    ORDEN_APLICACION_CHOICES = [
        (ORDEN_INTERESES_PRIMERO, 'Primero intereses, luego capital'),
        (ORDEN_CAPITAL_PRIMERO, 'Primero cuotas vencidas, luego intereses'),
    ]
    orden_aplicacion = models.CharField(
        max_length=20, choices=ORDEN_APLICACION_CHOICES, default=ORDEN_INTERESES_PRIMERO,
        verbose_name='Orden de aplicación de pagos',
        help_text='Cómo se reparte cada pago entre intereses pendientes y capital.',
    )

    def __str__(self):
        etiqueta = 'Deuda con' if self.es_deuda else 'Préstamo de'
        if self.concepto:
            return f'{etiqueta} {self.nombre_cliente} — {self.concepto}'
        return f'{etiqueta} {self.nombre_cliente}'

    @property
    def es_deuda(self):
        return self.rol == self.ROL_DEUDA

    @property
    def titulo(self):
        """Nombre legible: el concepto si existe, si no la contraparte."""
        return self.concepto or self.nombre_cliente

    def save(self, *args, **kwargs):
        if not self.pk and not self.saldo_actual:
            self.saldo_actual = self.monto_original
        super().save(*args, **kwargs)

    def actualizar_saldo(self, fecha_actual=None):
        """
        Recalcula el saldo_actual del préstamo hasta 'fecha_actual' (o hoy).

        Comportamiento:
        - Simula corte por corte con calculator.conciliar (ver sus reglas).
        - Genera un 'interes_cargo' en cada corte con cuotas vencidas sin pagar.
        - Guarda en cada pago cuánto fue a intereses y cuánto a capital.
        - saldo_actual = capital pendiente + intereses pendientes.
        - Actualiza saldo_actual, activo (si saldo <= 0), y ultimo_pago.
        - Persiste los cambios (y los nuevos cargos de interés).

        Este método tiene side-effects intencionales (crea registros de interés
        y hace save). Se llama desde vistas de lista/detalle y acciones de pago.
        """
        if fecha_actual is None:
            fecha_actual = timezone.localdate()

        with transaction.atomic():
            # DECISIÓN DE NEGOCIO (re-simulación retroactiva SIN perdones históricos):
            # se purgan TODOS los cargos de interés autogenerados y se regeneran desde
            # cero según la regla vigente. La simulación (calculator.conciliar) es la
            # única fuente de verdad de los interes_cargo y del reparto de cada pago.
            self.movimientos.filter(tipo='interes_cargo').delete()
            movimientos = list(self.movimientos.all())
            resultado = self.conciliar(fecha_actual, movimientos)

            Movimiento.objects.bulk_create([
                Movimiento(prestamo=self, fecha=c['fecha'], monto=c['monto'],
                           tipo='interes_cargo', descripcion=c['descripcion'])
                for c in resultado['cargos']
            ])

            # El reparto de cada pago queda registrado en el propio movimiento,
            # para que se vea cuánto fue a intereses y cuánto a capital con el
            # orden de aplicación vigente.
            aplicaciones = resultado['aplicaciones']
            cambiados = []
            for mov in movimientos:
                aplicado = aplicaciones.get(mov.pk)
                capital = aplicado['capital'] if aplicado else None
                intereses = aplicado['intereses'] if aplicado else None
                detalle = aplicado['detalle'] if aplicado else ''
                if (mov.aplicado_capital, mov.aplicado_intereses, mov.aplicacion) != (capital, intereses, detalle):
                    mov.aplicado_capital, mov.aplicado_intereses, mov.aplicacion = capital, intereses, detalle
                    cambiados.append(mov)
            if cambiados:
                Movimiento.objects.bulk_update(
                    cambiados, ['aplicado_capital', 'aplicado_intereses', 'aplicacion'])

            resumen = resultado['resumen']
            if resumen['periodos'] >= TOPE_PERIODOS:
                logger.warning(
                    "actualizar_saldo alcanzó el tope de %s períodos en el préstamo %s",
                    TOPE_PERIODOS, self.pk,
                )

            self.saldo_actual = resumen['saldo_total']
            pagos = [
                mov.fecha for mov in movimientos
                if mov.tipo == 'pago' and mov.fecha <= fecha_actual
            ]
            self.ultimo_pago = max(pagos) if pagos else None

            # Un saldo en cero cierra el préstamo. Si después se borra un pago
            # o se corrige un monto, el mismo recálculo lo vuelve a abrir.
            self.activo = self.saldo_actual > Decimal('0.00')

            super().save()
        return self.saldo_actual

    def conciliar(self, fecha_actual=None, movimientos=None):
        """Simulación completa sin escribir: filas por corte, reparto y resumen."""
        from .calculator import conciliar
        if fecha_actual is None:
            fecha_actual = timezone.localdate()
        if movimientos is None:
            movimientos = list(self.movimientos.exclude(tipo='interes_cargo'))
        return conciliar(
            monto_original=self.monto_original,
            tasa_anual=self.tasa_interes_anual,
            tipo_pago=self.tipo_pago,
            pago_fijo=self.pago_mensual,
            fecha_inicio=self.fecha_inicio,
            movimientos=movimientos,
            hasta=fecha_actual,
            tipo_interes=self.tipo_interes,
            orden_aplicacion=self.orden_aplicacion,
            max_periodos=TOPE_PERIODOS,
        )

    def periodos_transcurridos(self, fecha_actual=None):
        """Cuántos períodos completos ya vencieron desde `fecha_inicio`.

        Avanza el cursor período a período (igual que `actualizar_saldo`) en vez
        de dividir días entre 30: con relativedelta un préstamo mensual vence
        siempre el mismo día del mes, y la división daría un período de más o de
        menos según la longitud de los meses del camino.
        """
        if fecha_actual is None:
            fecha_actual = timezone.localdate()
        if fecha_actual <= self.fecha_inicio:
            return 0

        from .calculator import get_period_rate_and_delta, fecha_de_corte
        delta, _ = get_period_rate_and_delta(self.tasa_interes_anual, self.tipo_pago)

        transcurridos = 0
        # Tope de seguridad: 200 años de períodos semanales. Sin él, una
        # fecha_inicio corrupta (año 0001) colgaría la vista.
        while (transcurridos < TOPE_PERIODOS and
               fecha_de_corte(self.fecha_inicio, delta, transcurridos + 1) <= fecha_actual):
            transcurridos += 1
        return transcurridos

    @property
    def pagos_restantes(self):
        """Pagos que faltan a partir de hoy según el plazo pactado.

        None cuando el préstamo no tiene plazo (modo pago fijo sin plazo
        calculado): no es lo mismo "no faltan pagos" que "no se sabe".
        """
        if not self.plazo_meses:
            return None
        return max(self.plazo_meses - self.periodos_transcurridos(), 0)

    def get_amortizacion(self):
        """Tabla de banco (cuota francesa). La ficha usa get_proyeccion()."""
        from .calculator import build_amortization_schedule
        return build_amortization_schedule(
            monto=self.monto_original,
            tasa_anual=self.tasa_interes_anual,
            modo=self.modo,
            tipo_pago=self.tipo_pago,
            plazo=self.plazo_meses,
            pago_fijo=self.pago_mensual,
            fecha_inicio=self.fecha_inicio,
        )

    def get_proyeccion(self):
        """Plan si la cuota se cubre en cada corte. No escribe cargos.

        Usa la misma regla que actualizar_saldo: cubrir la cuota no genera
        interés y el saldo baja por el abono completo.
        """
        from .calculator import proyectar_cuota_cubierta
        enganche = sum(
            (m.monto for m in self.movimientos.filter(tipo='enganche')), Decimal('0.00'))
        return proyectar_cuota_cubierta(
            monto=self.monto_original - enganche,
            tasa_anual=self.tasa_interes_anual,
            tipo_pago=self.tipo_pago,
            pago_fijo=self.pago_mensual,
            fecha_inicio=self.fecha_inicio,
        )

    def registrar_incremento(self, monto_incremento, fecha, descripcion=None):
        if monto_incremento > 0:
            Movimiento.objects.create(
                prestamo=self,
                fecha=fecha,
                monto=Decimal(monto_incremento),
                tipo='incremento_capital',
                descripcion=descripcion or (
                    'Cargo adicional a la deuda' if self.es_deuda
                    else 'Incremento de capital solicitado por cliente'
                ),
            )
            self.actualizar_saldo(fecha)

class RegistroAuditoria(models.Model):
    """Bitácora de acciones financieras: quién hizo qué y cuándo.

    Se escribe desde las vistas mediante `registrar_auditoria()`. El objeto
    afectado se guarda de forma laxa (modelo + id + descripción) para que el
    registro sobreviva aunque el objeto original se elimine (on_delete=SET_NULL
    en el usuario, sin FK dura al objeto)."""
    ACCIONES = [
        ('crear', 'Crear'),
        ('editar', 'Editar'),
        ('borrar', 'Borrar'),
        ('pago', 'Registrar pago'),
        ('incremento', 'Registrar incremento'),
    ]
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='auditorias'
    )
    usuario_nombre = models.CharField(max_length=150, blank=True)  # copia por si se borra el user
    accion = models.CharField(max_length=20, choices=ACCIONES)
    modelo = models.CharField(max_length=50)          # p.ej. 'Prestamo', 'Movimiento'
    objeto_id = models.IntegerField(null=True, blank=True)
    detalle = models.CharField(max_length=255, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha']

    def __str__(self):
        return f"[{self.fecha:%Y-%m-%d %H:%M}] {self.usuario_nombre} {self.accion} {self.modelo}#{self.objeto_id}"


def prestamos_visibles(user):
    """Préstamos que el usuario puede ver: los suyos, o todos si es administrador."""
    qs = Prestamo.objects.all()
    return qs if getattr(user, 'is_superuser', False) else qs.filter(owner=user)


def movimientos_visibles(user):
    """Movimientos visibles: de sus préstamos, o de todos si es administrador."""
    qs = Movimiento.objects.all()
    return qs if getattr(user, 'is_superuser', False) else qs.filter(prestamo__owner=user)


def clientes_visibles(user):
    """Clientes visibles: los suyos, o todos si es administrador."""
    qs = Cliente.objects.all()
    return qs if getattr(user, 'is_superuser', False) else qs.filter(owner=user)


def registrar_auditoria(user, accion, modelo, objeto_id=None, detalle=''):
    """Crea una entrada de auditoría de forma segura (nunca rompe la vista)."""
    try:
        RegistroAuditoria.objects.create(
            usuario=user if getattr(user, 'is_authenticated', False) else None,
            usuario_nombre=getattr(user, 'username', '') or '',
            accion=accion,
            modelo=modelo,
            objeto_id=objeto_id,
            detalle=str(detalle)[:255],
        )
    except Exception:  # la auditoría no debe tumbar la operación principal
        import logging
        logging.getLogger('prestamos').exception("No se pudo registrar auditoría")


class Movimiento(models.Model):
    TIPO_CHOICES = [
        ('pago', 'Pago'),
        ('enganche', 'Enganche'),
        ('incremento_capital', 'Incremento de Capital'),
        ('interes_cargo', 'Cargo de Interés'),
    ]
    MONEDA_MXN = 'MXN'
    MONEDA_USD = 'USD'
    MONEDA_CHOICES = [(MONEDA_MXN, 'Pesos (MXN)'), (MONEDA_USD, 'Dólares (USD)')]

    prestamo = models.ForeignKey(Prestamo, on_delete=models.CASCADE, related_name='movimientos')
    fecha = models.DateField(default=timezone.localdate)  # Corregido con datetime
    # Siempre en pesos: es el importe que entra al cálculo del saldo.
    monto = models.DecimalField(max_digits=15, decimal_places=2)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    descripcion = models.TextField(blank=True)

    # Pagos en otra moneda: se conserva lo que realmente se entregó y el tipo
    # de cambio con que se convirtió, para poder conciliarlo después.
    moneda = models.CharField(max_length=3, choices=MONEDA_CHOICES, default=MONEDA_MXN)
    monto_divisa = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text='Importe en la moneda original (p. ej. dólares entregados).')
    tipo_cambio = models.DecimalField(
        max_digits=12, decimal_places=6, null=True, blank=True,
        help_text='Pesos por unidad de la moneda original.')

    # Reparto calculado por actualizar_saldo según el orden de aplicación.
    aplicado_capital = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    aplicado_intereses = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    aplicacion = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return f"{self.tipo.capitalize()} {self.id} - {self.monto} ({self.fecha})"

    @property
    def en_divisa(self):
        return self.moneda != self.MONEDA_MXN and self.monto_divisa is not None


class PagoReportado(models.Model):
    """Un pago que el deudor dice haber hecho y que no está registrado.

    No entra al saldo hasta que se confirma: confirmar crea el Movimiento de
    pago y lo enlaza, de modo que queda la huella de dónde salió.
    """
    ESTADO_PENDIENTE = 'pendiente'
    ESTADO_CONFIRMADO = 'confirmado'
    ESTADO_RECHAZADO = 'rechazado'
    ESTADO_CHOICES = [
        (ESTADO_PENDIENTE, 'Por verificar'),
        (ESTADO_CONFIRMADO, 'Confirmado'),
        (ESTADO_RECHAZADO, 'Rechazado'),
    ]

    prestamo = models.ForeignKey(Prestamo, on_delete=models.CASCADE, related_name='pagos_reportados')
    fecha = models.DateField()
    monto = models.DecimalField(max_digits=15, decimal_places=2)
    moneda = models.CharField(max_length=3, choices=Movimiento.MONEDA_CHOICES,
                              default=Movimiento.MONEDA_MXN)
    monto_divisa = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    tipo_cambio = models.DecimalField(max_digits=12, decimal_places=6, null=True, blank=True)
    comprobante = models.CharField(
        max_length=300, blank=True,
        help_text='Folio, referencia bancaria o liga al comprobante.')
    notas = models.TextField(blank=True)
    estado = models.CharField(max_length=10, choices=ESTADO_CHOICES, default=ESTADO_PENDIENTE)
    movimiento = models.OneToOneField(
        Movimiento, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reporte_origen')
    creado = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['fecha', 'id']

    def __str__(self):
        return f'Pago reportado {self.monto} ({self.fecha}) · {self.get_estado_display()}'



class Inversion(models.Model):
    """
    Una posición de inversión (CETES, un proyecto de Briq, un fondo…).

    No se conecta a ninguna plataforma: CETES y los instrumentos a tasa fija
    tienen rendimiento determinista desde la compra, así que con la operación
    registrada una vez se proyecta su valor a cualquier fecha. Los fondos no
    son proyectables y guardan su valor capturado a mano.

    La aritmética vive en prestamos/portafolio.py.
    """
    PLATAFORMA_CETESDIRECTO = 'cetesdirecto'
    PLATAFORMA_BRIQ = 'briq'
    PLATAFORMA_OTRA = 'otra'
    PLATAFORMA_CHOICES = [
        (PLATAFORMA_CETESDIRECTO, 'CetesDirecto'),
        (PLATAFORMA_BRIQ, 'Briq.mx'),
        (PLATAFORMA_OTRA, 'Otra'),
    ]

    TIPO_DESCUENTO = 'descuento'
    TIPO_TASA_FIJA = 'tasa_fija'
    TIPO_FONDO = 'fondo'
    TIPO_CHOICES = [
        (TIPO_DESCUENTO, 'A descuento (CETES, Bondes)'),
        (TIPO_TASA_FIJA, 'Tasa fija a plazo (Briq, pagarés)'),
        (TIPO_FONDO, 'Fondo de inversión (BONDDIA, ENERFIN)'),
    ]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        null=True, blank=True, related_name='inversiones',
        help_text='Usuario propietario. Aísla el portafolio entre cuentas.',
    )
    plataforma = models.CharField(max_length=20, choices=PLATAFORMA_CHOICES,
                                  default=PLATAFORMA_CETESDIRECTO)
    nombre = models.CharField(
        max_length=200,
        help_text='Ej: "CETES 28 días" o "Torre Guadalajara".',
    )
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default=TIPO_DESCUENTO)
    monto_invertido = models.DecimalField(max_digits=15, decimal_places=2)
    fecha_compra = models.DateField(default=timezone.localdate)
    tasa_anual = models.DecimalField(
        max_digits=6, decimal_places=3, default=Decimal('0'),
        help_text='Tasa nominal anual en %. No aplica a fondos.',
    )
    plazo_dias = models.IntegerField(
        default=0, help_text='Días al vencimiento. 0 en fondos (liquidez abierta).',
    )
    base_dias = models.IntegerField(
        default=360,
        help_text='360 para CETES (convención Banxico); 365 para el resto.',
    )
    valor_manual = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True,
        help_text='Valor capturado. Obligatorio en fondos, que no se proyectan.',
    )
    fecha_valor = models.DateField(
        null=True, blank=True,
        help_text='Fecha a la que corresponde el valor capturado. Las aportaciones y '
                  'retiros posteriores se suman o restan sobre él. Por defecto, la de compra.',
    )
    activa = models.BooleanField(default=True)
    notas = models.TextField(blank=True)
    creada = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    class Meta:
        ordering = ['-fecha_compra', '-id']

    def __str__(self):
        return f'{self.get_plataforma_display()} · {self.nombre}'

    @property
    def es_fondo(self):
        return self.tipo == self.TIPO_FONDO

    @property
    def fecha_vencimiento(self):
        """None en fondos: no vencen."""
        if self.es_fondo or not self.plazo_dias:
            return None
        return self.fecha_compra + datetime.timedelta(days=self.plazo_dias)

    def dias_devengados(self, hasta=None):
        from .portafolio import dias_transcurridos
        if self.es_fondo:
            return 0
        return dias_transcurridos(self.fecha_compra, hasta or timezone.localdate(),
                                  self.plazo_dias)

    def _suma(self, tipo):
        return sum((m.monto for m in self.movimientos.all() if m.tipo == tipo), Decimal('0.00'))

    @property
    def aportaciones(self):
        return self._suma(MovimientoInversion.TIPO_APORTACION)

    @property
    def retiros(self):
        return self._suma(MovimientoInversion.TIPO_RETIRO)

    @property
    def rendimientos_cobrados(self):
        return self._suma(MovimientoInversion.TIPO_RENDIMIENTO)

    @property
    def capital_invertido(self):
        """Dinero puesto de tu bolsillo: la compra inicial más aportaciones, menos retiros.

        Es distinto de `monto_invertido`, que sólo registra la operación de origen.
        """
        return self.monto_invertido + self.aportaciones - self.retiros

    def valor_estimado(self, hasta=None):
        """
        Valor de la posición a `hasta`, incluidas aportaciones y retiros.

        Con valor capturado (siempre en fondos, que no se proyectan) se parte de
        ese importe y se le aplican los movimientos POSTERIORES a `fecha_valor`:
        el corte ya refleja lo ocurrido hasta esa fecha, así que sumar de nuevo
        una aportación anterior la contaría dos veces.

        Sin valor capturado, cada aportación devenga por su cuenta desde su
        propia fecha: dinero que entró a mitad del plazo no puede rendir como si
        hubiera estado desde el inicio.
        """
        from .portafolio import valor_devengado, dias_transcurridos
        hasta = hasta or timezone.localdate()

        if self.valor_manual is not None:
            corte = self.fecha_valor or self.fecha_compra
            posteriores = Decimal('0.00')
            for mov in self.movimientos.all():
                if mov.fecha <= corte or mov.fecha > hasta:
                    continue
                if mov.tipo == MovimientoInversion.TIPO_APORTACION:
                    posteriores += mov.monto
                elif mov.tipo == MovimientoInversion.TIPO_RETIRO:
                    posteriores -= mov.monto
            return self.valor_manual + posteriores

        if self.es_fondo:
            # Sin captura no hay precio de mercado que valga; el capital es lo
            # único defendible.
            return self.capital_invertido

        valor = valor_devengado(self.monto_invertido, self.tasa_anual,
                                self.dias_devengados(hasta), self.base_dias)
        for mov in self.movimientos.all():
            if mov.fecha > hasta:
                continue
            if mov.tipo == MovimientoInversion.TIPO_APORTACION:
                dias = dias_transcurridos(mov.fecha, hasta, self.plazo_dias or 0)
                valor += valor_devengado(mov.monto, self.tasa_anual, dias, self.base_dias)
            elif mov.tipo == MovimientoInversion.TIPO_RETIRO:
                valor -= mov.monto
        return valor

    def valor_al_vencimiento(self):
        from .portafolio import valor_al_vencimiento
        if self.es_fondo or not self.plazo_dias:
            return None
        return valor_al_vencimiento(self.monto_invertido, self.tasa_anual,
                                    self.plazo_dias, self.base_dias)

    def rendimiento(self, hasta=None):
        """
        Ganancia sobre el capital realmente puesto, más lo ya cobrado.

        Se compara contra `capital_invertido` y no contra `monto_invertido`: una
        aportación es dinero tuyo, no ganancia, y restarla mal inflaría el
        rendimiento por el importe íntegro del aporte.
        """
        return self.valor_estimado(hasta) - self.capital_invertido + self.rendimientos_cobrados

    @property
    def vencida(self):
        vencimiento = self.fecha_vencimiento
        return bool(vencimiento and vencimiento <= timezone.localdate())

    def dias_para_vencer(self, hasta=None):
        vencimiento = self.fecha_vencimiento
        if not vencimiento:
            return None
        return (vencimiento - (hasta or timezone.localdate())).days


class MovimientoInversion(models.Model):
    """Aportaciones, retiros y rendimientos cobrados de una posición.

    Briq paga rendimientos periódicos que salen de la posición al bolsillo; sin
    registrarlos, el rendimiento total quedaría subestimado.
    """
    TIPO_APORTACION = 'aportacion'
    TIPO_RETIRO = 'retiro'
    TIPO_RENDIMIENTO = 'rendimiento'
    TIPO_CHOICES = [
        (TIPO_APORTACION, 'Aportación'),
        (TIPO_RETIRO, 'Retiro'),
        (TIPO_RENDIMIENTO, 'Rendimiento cobrado'),
    ]

    inversion = models.ForeignKey(Inversion, on_delete=models.CASCADE, related_name='movimientos')
    fecha = models.DateField(default=timezone.localdate)
    monto = models.DecimalField(max_digits=15, decimal_places=2)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    descripcion = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['fecha', 'id']

    def __str__(self):
        return f'{self.get_tipo_display()} {self.monto} ({self.fecha})'


def inversiones_visibles(user):
    """Posiciones visibles: las suyas, o todas si es administrador."""
    qs = Inversion.objects.all()
    return qs if getattr(user, 'is_superuser', False) else qs.filter(owner=user)
