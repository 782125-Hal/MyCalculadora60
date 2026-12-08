from django import forms
from django.utils import timezone
from decimal import Decimal

from .models import Cliente, Prestamo, Movimiento, Inversion, MovimientoInversion

ANIO_MINIMO = 1900
ANIO_MAXIMO = 2200


def validar_anio_razonable(fecha):
    """Rechaza años que harían correr miles de períodos en el saldo."""
    if fecha is None:
        return fecha
    if fecha.year < ANIO_MINIMO or fecha.year > ANIO_MAXIMO:
        raise forms.ValidationError(
            f'El año {fecha.year} queda fuera de {ANIO_MINIMO}–{ANIO_MAXIMO}.'
        )
    return fecha

class CalculatorForm(forms.Form):
    monto = forms.DecimalField(label='Monto del Préstamo', min_value=0)
    tasa = forms.DecimalField(label='Tasa de Interés Anual (%)', min_value=0)
    tipo_calculo = forms.ChoiceField(
        label='Tipo de Cálculo',
        choices=[('pago', 'Calcular Pago Mensual'), ('plazo', 'Calcular Plazo en Meses')]
    )
    pago_mensual = forms.DecimalField(label='Pago Mensual Deseado', min_value=0, required=False)
    plazo_meses = forms.IntegerField(label='Plazo Deseado (meses)', min_value=1, required=False)

    def clean(self):
        cleaned_data = super().clean()
        tipo = cleaned_data.get('tipo_calculo')
        pago = cleaned_data.get('pago_mensual')
        plazo = cleaned_data.get('plazo_meses')

        if tipo == 'pago' and not plazo:
            self.add_error('plazo_meses', 'Proporcione el plazo para calcular el pago.')
        if tipo == 'plazo' and not pago:
            self.add_error('pago_mensual', 'Proporcione el pago para calcular el plazo.')

        return cleaned_data


class RegistrationForm(forms.Form):
    nombre = forms.CharField(label='Nombre del Cliente', max_length=200)
    fecha_inicio = forms.DateField(label='Fecha del Préstamo', initial=timezone.localdate)

    def clean_fecha_inicio(self):
        return validar_anio_razonable(self.cleaned_data.get('fecha_inicio'))
    monto = forms.DecimalField(widget=forms.HiddenInput())
    tasa = forms.DecimalField(widget=forms.HiddenInput())
    pago_mensual = forms.DecimalField(widget=forms.HiddenInput())
    plazo_meses = forms.IntegerField(widget=forms.HiddenInput())


class RegistrarPrestamoForm(forms.Form):
    """
    Alta de un préstamo otorgado o de una deuda propia.

    Sólo uno de `plazo_meses` / `pago_mensual` es obligatorio, según `modo`.
    Ninguno de los dos se prellena con 0: un 0 se lee como "campo ya lleno"
    pero no pasa la validación, que era la causa de que el alta no avanzara.
    """
    rol = forms.ChoiceField(
        label='Tipo de registro',
        choices=Prestamo.ROL_CHOICES,
        initial=Prestamo.ROL_PRESTAMO,
        help_text='"Deuda propia" es para lo que tú debes: una casa, un terreno, un auto.',
    )
    concepto = forms.CharField(
        label='Concepto', max_length=200, required=False,
        help_text='Opcional. Ej: "Terreno en Misiones".',
    )
    nombre = forms.CharField(
        label='Contraparte', max_length=200,
        help_text='El cliente que te debe, o el acreedor / vendedor al que le debes.',
    )
    telefono = forms.CharField(label='Teléfono', max_length=20, required=False)
    monto_original = forms.DecimalField(
        label='Monto Original',
        min_value=Decimal('0.01'), decimal_places=2, max_digits=15,
        error_messages={'min_value': 'El monto debe ser mayor que cero.'},
    )
    tasa_interes_anual = forms.DecimalField(
        label='Tasa de Interés Anual (%)',
        min_value=Decimal('0'), decimal_places=2, max_digits=5,
        help_text='Usa 0 si no genera intereses.',
    )
    tipo_pago = forms.ChoiceField(
        label='Frecuencia de Pago',
        choices=[('mensual', 'Mensual'), ('semanal', 'Semanal')]
    )
    fecha_inicio = forms.DateField(
        label='Fecha de Inicio', initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
    )
    modo = forms.ChoiceField(
        label='Modo',
        choices=[('fixed_term', 'Plazo Fijo — sé en cuántos períodos se liquida'),
                 ('fixed_payment', 'Pago Fijo — sé cuánto se paga cada período')],
    )
    plazo_meses = forms.IntegerField(label='Plazo en Períodos', min_value=1, required=False)
    pago_mensual = forms.DecimalField(
        label='Pago por Período',
        min_value=Decimal('0.01'), decimal_places=2, max_digits=15, required=False,
        error_messages={'min_value': 'El pago debe ser mayor que cero.'},
    )

    def clean(self):
        cleaned_data = super().clean()
        modo = cleaned_data.get('modo')
        plazo = cleaned_data.get('plazo_meses')
        pago = cleaned_data.get('pago_mensual')

        if modo == 'fixed_term' and not plazo:
            self.add_error('plazo_meses',
                           'En modo Plazo Fijo debes indicar en cuántos períodos se liquida.')
        if modo == 'fixed_payment' and not pago:
            self.add_error('pago_mensual',
                           'En modo Pago Fijo debes indicar cuánto se paga cada período.')
        if cleaned_data.get('fecha_inicio'):
            try:
                validar_anio_razonable(cleaned_data['fecha_inicio'])
            except forms.ValidationError as exc:
                self.add_error('fecha_inicio', exc)

        return cleaned_data


# ============================================
# Forms para acciones manuales (Fase 2)
# Reemplazan el manejo crudo de request.POST.get()
# ============================================

class DivisaFormMixin(forms.Form):
    """Pagos en dólares: guarda lo entregado, el tipo de cambio y los pesos.

    Con moneda USD basta capturar los dólares y uno de los otros dos datos:
    el tipo de cambio (y se calculan los pesos) o los pesos acreditados (y se
    deduce el tipo de cambio). Así un pago de 620 USD que se acreditó como
    13,000 queda con su tipo de cambio implícito de 20.967742.
    """
    moneda = forms.ChoiceField(
        label='Moneda', choices=Movimiento.MONEDA_CHOICES,
        initial=Movimiento.MONEDA_MXN, required=False,
    )
    monto_divisa = forms.DecimalField(
        label='Monto en dólares', required=False,
        min_value=Decimal('0.01'), decimal_places=2, max_digits=15,
    )
    tipo_cambio = forms.DecimalField(
        label='Tipo de cambio (pesos por dólar)', required=False,
        min_value=Decimal('0.000001'), decimal_places=6, max_digits=12,
    )

    def clean(self):
        cleaned = super().clean()
        moneda = cleaned.get('moneda') or Movimiento.MONEDA_MXN
        cleaned['moneda'] = moneda
        if moneda == Movimiento.MONEDA_MXN:
            cleaned['monto_divisa'] = None
            cleaned['tipo_cambio'] = None
            if cleaned.get('monto') is None and 'monto' not in self.errors:
                self.add_error('monto', 'Captura el monto en pesos.')
            return cleaned

        divisa = cleaned.get('monto_divisa')
        tc = cleaned.get('tipo_cambio')
        pesos = cleaned.get('monto')
        if divisa is None:
            self.add_error('monto_divisa', 'Captura cuántos dólares se entregaron.')
            return cleaned
        if tc is not None:
            cleaned['monto'] = (divisa * tc).quantize(Decimal('0.01'))
        elif pesos is not None:
            cleaned['tipo_cambio'] = (pesos / divisa).quantize(Decimal('0.000001'))
        else:
            self.add_error('tipo_cambio', 'Captura el tipo de cambio o el monto en pesos.')
        return cleaned


class PagoForm(DivisaFormMixin):
    """Formulario para registrar un pago (o el enganche) contra un préstamo."""
    TIPO_CHOICES = [('pago', 'Mensualidad / abono'), ('enganche', 'Enganche')]

    tipo = forms.ChoiceField(label='Tipo', choices=TIPO_CHOICES, initial='pago', required=False)
    monto = forms.DecimalField(
        label='Monto del Pago (pesos)',
        min_value=Decimal('0.01'),
        decimal_places=2,
        max_digits=15,
        required=False,
    )
    fecha = forms.DateField(
        label='Fecha del Pago',
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'})
    )
    descripcion = forms.CharField(
        label='Descripción',
        required=False,
        max_length=200,
        initial='Pago registrado'
    )

    def clean_tipo(self):
        return self.cleaned_data.get('tipo') or 'pago'

    def clean_monto(self):
        monto = self.cleaned_data['monto']
        if monto is not None and monto <= 0:
            raise forms.ValidationError("El monto debe ser mayor que cero.")
        return monto


class IncrementoForm(forms.Form):
    """Formulario para registrar un incremento de capital."""
    monto = forms.DecimalField(
        label='Monto del Incremento',
        min_value=Decimal('0.01'),
        decimal_places=2,
        max_digits=15,
    )
    fecha = forms.DateField(
        label='Fecha del Incremento',
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'})
    )
    descripcion = forms.CharField(
        label='Descripción',
        required=False,
        max_length=200,
        initial='Incremento de capital'
    )

    def clean_monto(self):
        monto = self.cleaned_data['monto']
        if monto <= 0:
            raise forms.ValidationError("El monto debe ser mayor que cero.")
        return monto


class MovimientoForm(DivisaFormMixin):
    """Formulario para editar un movimiento existente (pago, enganche o incremento)."""
    monto = forms.DecimalField(
        label='Monto (pesos)',
        min_value=Decimal('0.01'),
        decimal_places=2,
        max_digits=15,
        required=False,
    )
    fecha = forms.DateField(
        label='Fecha',
        widget=forms.DateInput(attrs={'type': 'date'})
    )
    descripcion = forms.CharField(
        label='Descripción',
        required=False,
        max_length=300,
        widget=forms.Textarea(attrs={'rows': 2})
    )

    def clean_monto(self):
        monto = self.cleaned_data['monto']
        if monto is not None and monto <= 0:
            raise forms.ValidationError("El monto debe ser mayor que cero.")
        return monto


class PagoReportadoForm(DivisaFormMixin):
    """Un pago que el deudor dice haber hecho y que no aparece registrado."""
    fecha = forms.DateField(label='Fecha del pago', widget=forms.DateInput(attrs={'type': 'date'}))
    monto = forms.DecimalField(
        label='Monto (pesos)', required=False,
        min_value=Decimal('0.01'), decimal_places=2, max_digits=15,
    )
    comprobante = forms.CharField(
        label='Comprobante', required=False, max_length=300,
        help_text='Folio, referencia bancaria o liga al comprobante.',
    )
    notas = forms.CharField(label='Notas', required=False, widget=forms.Textarea(attrs={'rows': 2}))

    def clean_fecha(self):
        return validar_anio_razonable(self.cleaned_data.get('fecha'))


class PrestamoEditForm(forms.Form):
    """Formulario simple para editar datos básicos de un préstamo."""
    monto_original = forms.DecimalField(
        label='Monto Original',
        min_value=Decimal('0.01'),
        decimal_places=2,
        max_digits=15,
    )
    tasa_interes_anual = forms.DecimalField(
        label='Tasa de Interés Anual (%)',
        min_value=Decimal('0'),
        decimal_places=2,
        max_digits=5,
    )
    tipo_pago = forms.ChoiceField(
        label='Frecuencia de Pago',
        choices=[('mensual', 'Mensual'), ('semanal', 'Semanal')],
    )
    # El usuario razona en "cuántos pagos me faltan", no en "cuál es el plazo
    # total desde la fecha de inicio". La vista traduce este número a
    # plazo_meses sumándole los períodos ya vencidos. Vacío = no tocar el plazo,
    # para que quien sólo venga a corregir la tasa no lo borre sin querer.
    pagos_restantes = forms.IntegerField(
        label='Pagos que faltan',
        required=False,
        min_value=0,
        max_value=10000,
        help_text='Cuántos pagos quedan pendientes a partir de hoy. '
                  'Déjalo vacío para no modificar el plazo.',
    )

    fecha_inicio = forms.DateField(
        label='Fecha de inicio', required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
        help_text='Los cortes caen este día de cada mes. Vacío = no tocar.',
    )
    tipo_interes = forms.ChoiceField(
        label='Interés moratorio', choices=Prestamo.TIPO_INTERES_CHOICES, required=False,
    )
    orden_aplicacion = forms.ChoiceField(
        label='Orden de aplicación de pagos', choices=Prestamo.ORDEN_APLICACION_CHOICES,
        required=False,
    )

    def clean_fecha_inicio(self):
        return validar_anio_razonable(self.cleaned_data.get('fecha_inicio'))

    def clean(self):
        cleaned = super().clean()
        monto = cleaned.get('monto_original')
        tasa = cleaned.get('tasa_interes_anual')
        if monto is not None and monto <= 0:
            self.add_error('monto_original', "El monto debe ser mayor que cero.")
        if tasa is not None and tasa < 0:
            self.add_error('tasa_interes_anual', "La tasa no puede ser negativa.")
        return cleaned


class CrearPrestamoSimpleForm(forms.Form):
    """Valida el formulario simple de creación de préstamo.

    Los nombres de los campos coinciden con los del template
    (crear_prestamo.html): 'cliente', 'monto', 'periodos_totales', etc.
    """
    cliente = forms.ModelChoiceField(
        label='Cliente',
        queryset=Cliente.objects.all(),
        error_messages={'invalid_choice': 'El cliente seleccionado no existe.'},
    )
    monto = forms.DecimalField(
        label='Monto', min_value=Decimal('0.01'), decimal_places=2, max_digits=15,
    )
    tasa_interes_anual = forms.DecimalField(
        label='Tasa de Interés Anual (%)', min_value=Decimal('0'), decimal_places=2, max_digits=5,
    )
    tipo_pago = forms.ChoiceField(
        label='Frecuencia de Pago',
        choices=[('mensual', 'Mensual'), ('semanal', 'Semanal')],
    )
    fecha_inicio = forms.DateField(label='Fecha de Inicio', initial=timezone.localdate)

    def clean_fecha_inicio(self):
        return validar_anio_razonable(self.cleaned_data.get('fecha_inicio'))
    periodos_totales = forms.IntegerField(
        label='Plazo en Periodos', min_value=1, max_value=600, initial=36,
    )


class RegistrarInversionForm(forms.Form):
    """Valida los campos escalares de la calculadora de inversiones.

    Los nombres coinciden con los del template (inversiones.html).
    Los movimientos simulados (movimiento_*_{idx}) se procesan aparte.
    """
    inversionInicial = forms.DecimalField(
        label='Inversión Inicial', min_value=Decimal('0.01'), decimal_places=2, max_digits=15,
    )
    tasaDescuento = forms.DecimalField(
        label='Tasa de Descuento (%)', min_value=Decimal('0'), decimal_places=2, max_digits=5,
    )
    anos = forms.IntegerField(label='Años', min_value=1, max_value=100)
    fecha_inicio_simulacion = forms.DateField(
        label='Fecha de Inicio', required=False, initial=timezone.localdate,
    )


class InversionForm(forms.Form):
    """Alta y edición de una posición del portafolio.

    Los campos obligatorios dependen del tipo: un fondo no tiene plazo ni tasa
    proyectable y necesita valor capturado; los demás necesitan tasa y plazo
    para poder proyectarse.
    """
    plataforma = forms.ChoiceField(label='Plataforma', choices=Inversion.PLATAFORMA_CHOICES)
    nombre = forms.CharField(
        label='Instrumento', max_length=200,
        help_text='Ej: "CETES 28 días" o "Torre Guadalajara".',
    )
    tipo = forms.ChoiceField(
        label='Tipo de instrumento', choices=Inversion.TIPO_CHOICES,
        help_text='Los fondos no se proyectan: hay que capturar su valor.',
    )
    monto_invertido = forms.DecimalField(
        label='Monto invertido', min_value=Decimal('0.01'),
        max_digits=15, decimal_places=2,
        error_messages={'min_value': 'El monto debe ser mayor que cero.'},
    )
    fecha_compra = forms.DateField(
        label='Fecha de compra', initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
    )
    tasa_anual = forms.DecimalField(
        label='Tasa anual (%)', required=False, min_value=Decimal('0'),
        max_digits=6, decimal_places=3,
        help_text='La tasa nominal que te dieron al contratar.',
    )
    plazo_dias = forms.IntegerField(
        label='Plazo (días)', required=False, min_value=1,
        help_text='CETES: 28, 91, 182, 364… Briq: el plazo del proyecto.',
    )
    base_dias = forms.ChoiceField(
        label='Base de cálculo',
        choices=[(360, '360 días — CETES y mercado de dinero'), (365, '365 días — resto')],
        initial=360,
    )
    valor_manual = forms.DecimalField(
        label='Valor actual capturado', required=False, min_value=Decimal('0'),
        max_digits=15, decimal_places=2,
        help_text='Obligatorio en fondos. En los demás, sólo si quieres forzar un valor.',
    )
    fecha_valor = forms.DateField(
        label='Valor a la fecha', required=False,
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
        help_text='A qué día corresponde el valor capturado. Las aportaciones y retiros '
                  'posteriores se suman o restan sobre él. Vacío = fecha de compra.',
    )
    notas = forms.CharField(label='Notas', required=False, widget=forms.Textarea(attrs={'rows': 2}))

    def clean(self):
        cleaned = super().clean()
        tipo = cleaned.get('tipo')

        if tipo == Inversion.TIPO_FONDO:
            if cleaned.get('valor_manual') is None:
                self.add_error('valor_manual',
                               'Un fondo no se puede proyectar: captura su valor actual.')
        else:
            if not cleaned.get('tasa_anual'):
                self.add_error('tasa_anual', 'Indica la tasa anual para poder proyectar el valor.')
            if not cleaned.get('plazo_dias'):
                self.add_error('plazo_dias', 'Indica el plazo en días para poder proyectar el valor.')

        return cleaned


class MovimientoInversionForm(forms.Form):
    """Aportación, retiro o rendimiento cobrado sobre una posición."""
    tipo = forms.ChoiceField(choices=MovimientoInversion.TIPO_CHOICES)
    monto = forms.DecimalField(min_value=Decimal('0.01'), max_digits=15, decimal_places=2,
                               error_messages={'min_value': 'El monto debe ser mayor que cero.'})
    fecha = forms.DateField(required=False, initial=timezone.localdate)
    descripcion = forms.CharField(max_length=200, required=False)

    def clean_fecha(self):
        return self.cleaned_data.get('fecha') or timezone.localdate()
