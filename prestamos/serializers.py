from decimal import Decimal

from rest_framework import serializers
from .models import Cliente, Prestamo, Movimiento


class ClienteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Cliente
        fields = ['id', 'nombre', 'telefono']


class MovimientoSerializer(serializers.ModelSerializer):
    class Meta:
        model = Movimiento
        fields = ['id', 'prestamo', 'fecha', 'monto', 'tipo', 'descripcion',
                  'moneda', 'monto_divisa', 'tipo_cambio',
                  'aplicado_capital', 'aplicado_intereses', 'aplicacion']
        read_only_fields = ['id', 'aplicado_capital', 'aplicado_intereses', 'aplicacion']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Al editar, el préstamo no se puede reasignar. Sin esto, un usuario
        # movía su movimiento al préstamo de otra cuenta.
        if getattr(self, 'instance', None) is not None and 'prestamo' in self.fields:
            self.fields['prestamo'].read_only = True


class PrestamoSerializer(serializers.ModelSerializer):
    movimientos = MovimientoSerializer(many=True, read_only=True)
    amortizacion = serializers.SerializerMethodField()

    class Meta:
        model = Prestamo
        fields = [
            'id', 'rol', 'concepto', 'cliente', 'nombre_cliente', 'telefono',
            'monto_original', 'tasa_interes_anual', 'tipo_pago',
            'fecha_inicio', 'saldo_actual', 'pago_mensual',
            'plazo_meses', 'activo', 'ultimo_pago', 'modo',
            'tipo_interes', 'orden_aplicacion',
            'movimientos', 'amortizacion',
        ]
        read_only_fields = ['id', 'saldo_actual', 'ultimo_pago', 'movimientos', 'amortizacion']

    def validate_cliente(self, cliente):
        request = self.context.get('request')
        if cliente is None or request is None or request.user.is_superuser:
            return cliente
        if cliente.owner_id != request.user.id:
            raise serializers.ValidationError('El cliente no pertenece a su cuenta.')
        return cliente

    def validate_fecha_inicio(self, value):
        if value.year < 1900 or value.year > 2200:
            raise serializers.ValidationError('El año queda fuera de 1900–2200.')
        return value

    def get_amortizacion(self, obj):
        return obj.get_amortizacion()


class PrestamoListSerializer(serializers.ModelSerializer):
    """Serializer ligero para listados (sin amortización ni movimientos)."""
    class Meta:
        model = Prestamo
        fields = [
            'id', 'rol', 'concepto', 'nombre_cliente', 'telefono', 'monto_original',
            'tasa_interes_anual', 'tipo_pago', 'fecha_inicio',
            'saldo_actual', 'activo', 'modo',
        ]


class RegistrarPagoSerializer(serializers.Serializer):
    monto = serializers.DecimalField(max_digits=15, decimal_places=2, min_value=Decimal('0.01'))
    fecha = serializers.DateField()
    descripcion = serializers.CharField(required=False, default='Pago registrado')


class RegistrarIncrementoSerializer(serializers.Serializer):
    monto = serializers.DecimalField(max_digits=15, decimal_places=2, min_value=Decimal('0.01'))
    fecha = serializers.DateField()
    descripcion = serializers.CharField(required=False, default='Incremento de capital')
