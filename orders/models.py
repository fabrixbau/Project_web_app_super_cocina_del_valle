# NOTA TEMPORAL PARA APRENDIZAJE:
# Este bloque también guarda repartidor, quién lo asignó y hora de asignación del pedido.
# Registramos quién inició la atención; pago puede quedar vacío para recoger. El ciclo de
# estados puede reiniciarse sin borrar el historial. Borra esta nota después de leerla.
# Order representa el encabezado del pedido (cliente, entrega, pago y estado). OrderItem
# conserva una fotografía del paquete elegido para que el historial no cambie si mañana
# editamos el menú o los precios. DailyOrderCounter genera folios diarios seguros.
# Borra esta nota después de leerla.
# Las partidas individuales guardan configuración, firma y bandera Modificado como snapshot;
# no dependen de que la receta futura conserve las mismas opciones. Borra esta nota.
# El valor interno `card` se conserva para no romper pedidos anteriores, pero su nombre
# visible es Terminal porque el cobro se realiza presencialmente, no en línea. Borra esta nota.

import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from menu.models import DailyMenu, MealPackage, Product


class DailyOrderCounter(models.Model):
    operating_date = models.DateField(primary_key=True)
    last_number = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.operating_date}: {self.last_number}"


class Customer(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: Customer guarda a la persona una sola vez;
    # sus domicilios viven en CustomerAddress porque un cliente puede pedir desde
    # más de una dirección. Borra esta nota después de leerla.
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, blank=True)
    phone_key = models.CharField(max_length=30, blank=True, db_index=True, editable=False)
    notes = models.TextField(blank=True)
    # NOTA TEMPORAL PARA APRENDIZAJE: saldo a favor por depósitos adelantados (ver
    # CustomerCreditMovement, al final de este archivo). Es un total cacheado —igual
    # que available_quantity en DailyProductStock— para no tener que sumar todo el
    # historial de movimientos cada vez que se muestra durante la captura de un
    # pedido; el ledger sigue siendo la fuente de verdad para auditoría. Borra esta
    # nota después de leerla.
    credit_balance = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "id")
        constraints = [
            # Un celular = un cliente (con o sin +52). Se agregó cuando producción quedó
            # sin duplicados (ver Clientes › Duplicados). Los clientes sin teléfono no cuentan.
            models.UniqueConstraint(
                fields=("phone_key",), condition=~models.Q(phone_key=""),
                name="unique_customer_phone_key",
                violation_error_message="Este celular ya pertenece a otro cliente.",
            ),
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        from .phones import phone_key
        self.phone_key = phone_key(self.phone)
        if kwargs.get("update_fields") and "phone" in kwargs["update_fields"]:
            kwargs["update_fields"] = (*kwargs["update_fields"], "phone_key")
        return super().save(*args, **kwargs)


class CustomerAddress(models.Model):
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name="addresses")
    street = models.CharField(max_length=150)
    exterior_number = models.CharField(max_length=20)
    interior_number = models.CharField(max_length=20, blank=True)
    neighborhood = models.CharField(max_length=150, blank=True)
    references = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at", "id")

    def __str__(self):
        return f"{self.street} {self.exterior_number}"


class DeliveryStreet(models.Model):
    """Calle de la zona de reparto con su rango de números (la colonia no importa)."""

    name = models.CharField("calle", max_length=120)
    number_from = models.PositiveIntegerField("desde el número", null=True, blank=True)
    number_to = models.PositiveIntegerField("hasta el número", null=True, blank=True)
    is_active = models.BooleanField("activa", default=True)

    class Meta:
        ordering = ("name",)
        verbose_name = "calle de reparto"
        verbose_name_plural = "calles de reparto"

    def __str__(self):
        if self.number_from is None or self.number_to is None:
            return f"{self.name} (toda la calle)"
        return f"{self.name} ({self.number_from}–{self.number_to})"


class Order(models.Model):
    class OrderType(models.TextChoices):
        PICKUP = "pickup", "Recoger en la fonda"
        DELIVERY = "delivery", "Entrega a domicilio"

    class Source(models.TextChoices):
        PUBLIC_WEB = "public_web", "Portal público"
        INTERNAL = "internal", "Captura interna"

    class Status(models.TextChoices):
        DRAFT = "draft", "Capturando"
        PENDING_CONFIRMATION = "pending_confirmation", "Pendiente de confirmar"
        CONFIRMED = "confirmed", "Confirmado"
        SCHEDULED = "scheduled", "Programado"
        PREPARING = "preparing", "En preparación"
        READY = "ready", "Listo"
        OUT_FOR_DELIVERY = "out_for_delivery", "En reparto"
        PICKED_UP = "picked_up", "Recogido"
        DELIVERED = "delivered", "Entregado"
        CANCELED = "canceled", "Cancelado"
        TRANSFERRED = "transferred", "Transferido a mesa"

    class PaymentMethod(models.TextChoices):
        CASH = "cash", "Efectivo"
        CARD = "card", "Terminal"
        TRANSFER = "transfer", "Transferencia"
        CREDIT = "credit", "Saldo a favor"

    public_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    daily_number = models.PositiveIntegerField(editable=False)
    operating_date = models.DateField(default=timezone.localdate)
    order_type = models.CharField(max_length=20, choices=OrderType.choices)
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.PUBLIC_WEB)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="internal_orders_created",
    )
    agenda_customer = models.ForeignKey(
        Customer, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="orders",
    )
    agenda_address = models.ForeignKey(
        CustomerAddress, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="orders",
    )
    requested_for = models.DateTimeField("hora solicitada", null=True, blank=True)
    requested_date = models.DateField("fecha solicitada", null=True, blank=True)
    requested_time = models.TimeField("hora solicitada", null=True, blank=True)
    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.PENDING_CONFIRMATION
    )
    customer_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30)
    street = models.CharField(max_length=150, blank=True)
    exterior_number = models.CharField(max_length=20, blank=True)
    interior_number = models.CharField(max_length=20, blank=True)
    neighborhood = models.CharField(max_length=150, blank=True)
    references = models.TextField(blank=True)
    # Portal de clientes: el domicilio quedó fuera de las calles de reparto, o el cliente
    # omitió su domicilio porque su celular ya está registrado (el personal lo confirma).
    outside_delivery_zone = models.BooleanField("fuera de zona", default=False)
    # Pedido web asociado a la agenda: el nombre principal pasa a ser el del cliente registrado
    # y aquí se conserva el nombre con el que llegó el pedido (p. ej. "Hija de Tello").
    web_customer_name = models.CharField("nombre con el que pidió", max_length=150, blank=True)
    address_from_agenda = models.BooleanField("usar domicilio registrado", default=False)
    notes = models.TextField(blank=True)
    payment_method = models.CharField(max_length=20, choices=PaymentMethod.choices, blank=True)
    needs_change = models.BooleanField(default=False)
    cash_tendered = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)],
    )
    # NOTA TEMPORAL PARA APRENDIZAJE: estos campos no calculan el cambio; registran
    # que el repartidor ya lo devolvió o concilió con Caja al cierre. Así distinguimos
    # el monto solicitado de su conciliación real. Borra esta nota al leerla.
    cash_settlement_confirmed = models.BooleanField(default=False)
    cash_settlement_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="cash_settlements_confirmed",
    )
    cash_settlement_at = models.DateTimeField(null=True, blank=True)
    # NOTA TEMPORAL PARA APRENDIZAJE: liberar en Caja sólo retira el pedido de su
    # bandeja. No cambia el estado de preparación o reparto, porque son procesos
    # independientes. Borra esta nota después de leerla.
    cashier_released_at = models.DateTimeField(null=True, blank=True)
    cashier_released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="cashier_orders_released",
    )
    # NOTA TEMPORAL PARA APRENDIZAJE: una transferencia puede tardar en reflejarse en
    # el banco. Todo pedido con forma de pago Transferencia queda "por validar" hasta
    # que Administrador la confirma en Caja > Transferencias. Es independiente de
    # Liberar de Caja y del estado operativo (igual que los adeudos). Si la forma de
    # pago cambia, la confirmación se borra. Borra esta nota después de leerla.
    transfer_confirmed_at = models.DateTimeField(null=True, blank=True)
    transfer_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="transfers_confirmed",
    )
    total = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    # NOTA TEMPORAL PARA APRENDIZAJE: el saldo a favor de un cliente (ver
    # CustomerCreditMovement) se aplica de forma automática, hasta cubrir el total,
    # al cerrar la captura del pedido — nunca antes, porque el total todavía puede
    # cambiar mientras se sigue editando. `credit_applied` guarda cuánto se descontó
    # así, para que el ticket/recibo y el cálculo de lo que falta por cobrar (para
    # Caja o para dejarlo a cuenta) usen `total - credit_applied` en vez del total
    # completo. Borra esta nota después de leerla.
    credit_applied = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)],
    )
    # NOTA TEMPORAL PARA APRENDIZAJE: cuando un cliente de Recoger decide comer en el
    # restaurante, el pedido se "transfiere" a una mesa nueva — este campo apunta a
    # esa mesa mientras el pedido está en estado Transferido a mesa. Se limpia (vuelve
    # a None) si el pedido se reabre después. Es OneToOneField (no un FK cualquiera)
    # para que el lado de la mesa (`table_account.transferred_from_order`) dé
    # directamente el pedido, sin manager — cada mesa nueva la crea un solo pedido,
    # así que la relación siempre es 1 a 1 en la práctica; que este campo cambie de
    # valor con el tiempo (un mismo pedido puede transferirse varias veces al día,
    # cada vez a una mesa nueva) no choca con esa unicidad porque cada mesa objetivo
    # sigue siendo distinta. Borra esta nota después de leerla.
    transferred_to_table = models.OneToOneField(
        "tables.TableAccount", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="transferred_from_order",
    )
    # NOTA TEMPORAL PARA APRENDIZAJE: la mesa contraria a `transferred_to_table` — si
    # este pedido se creó transfiriendo una mesa que no tenía pedido de origen, aquí
    # queda esa mesa. A diferencia del campo de arriba, éste nunca cambia después de
    # creado el pedido (un pedido no "nace" dos veces). Borra esta nota.
    transferred_from_table = models.OneToOneField(
        "tables.TableAccount", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="transferred_to_order",
    )
    # NOTA TEMPORAL PARA APRENDIZAJE: la propina de reparto no modifica el consumo.
    # Se guarda aparte para saber cuánto devolver al repartidor cuando el restaurante
    # la cobró por Terminal o Transferencia. Borra esta nota después de leerla.
    delivery_tip_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)],
    )
    delivery_tip_recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="delivery_tips_received",
    )
    delivery_tip_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="delivery_tips_updated",
    )
    delivery_tip_updated_at = models.DateTimeField(null=True, blank=True)
    attention_started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="orders_attention_started",
    )
    attention_started_at = models.DateTimeField(null=True, blank=True)
    # Aviso de entrega próxima: guarda la hora solicitada que alguien marcó como "Enterado".
    # Si después cambia la hora del pedido, ya no coincide y el aviso vuelve a encenderse.
    delivery_reminder_ack_for = models.DateTimeField(null=True, blank=True)
    delivery_reminder_ack_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="delivery_reminders_acknowledged",
    )
    delivery_reminder_ack_at = models.DateTimeField(null=True, blank=True)
    delivery_person = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="assigned_delivery_orders",
    )
    delivery_assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="delivery_assignments_made",
    )
    delivery_assigned_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(
            fields=["operating_date", "daily_number"], name="unique_daily_order_number"
        )]

    def __str__(self):
        return f"#{self.formatted_number} · {self.operating_date}"

    @property
    def formatted_number(self):
        # NOTA TEMPORAL PARA APRENDIZAJE: el consecutivo sigue guardándose como
        # un número sencillo que reinicia cada día. Aquí sólo construimos el
        # folio visible uniendo día + mes + consecutivo. Borra esta nota al leerla.
        return f"{self.operating_date:%d%m}{self.daily_number:03d}"

    @property
    def change_required(self):
        # NOTA TEMPORAL PARA APRENDIZAJE: usa amount_due (total menos el saldo a
        # favor ya aplicado), no total — si el cliente ya cubrió parte con su
        # depósito, sólo necesitaba tender lo suficiente para cubrir lo restante.
        # Borra esta nota después de leerla.
        if self.needs_change and self.cash_tendered is not None:
            return self.cash_tendered - self.amount_due
        return None

    @property
    def courier_return_amount(self):
        """Efectivo total que el repartidor debe reintegrar a Caja."""
        if self.payment_method != self.PaymentMethod.CASH:
            return None
        return self.cash_tendered if self.cash_tendered is not None else self.amount_due

    @property
    def total_with_delivery_tip(self):
        return self.total + self.delivery_tip_amount

    # Estados en los que una transferencia ya no se valida aquí: capturas sin cerrar,
    # cancelados y pedidos pasados a mesa (la mesa cobra por su cuenta).
    TRANSFER_EXCLUDED_STATUSES = ("draft", "canceled", "transferred")

    @property
    def transfer_pending(self):
        return (
            self.payment_method == self.PaymentMethod.TRANSFER
            and self.transfer_confirmed_at is None
            and self.status not in self.TRANSFER_EXCLUDED_STATUSES
        )

    @property
    def transfer_expected_amount(self):
        """Lo que debe llegar al banco: lo que falta cobrar más la propina de reparto."""
        return self.amount_due + self.delivery_tip_amount

    @property
    def amount_due(self):
        # NOTA TEMPORAL PARA APRENDIZAJE: lo que realmente falta cobrar después de
        # descontar el saldo a favor ya aplicado (credit_applied, ver
        # CustomerCreditMovement) — `total` en sí nunca se reduce, sigue siendo el
        # valor real del pedido; esto es lo que Caja debe exigir en efectivo/tarjeta/
        # transferencia. Borra esta nota después de leerla.
        return max(self.total - self.credit_applied, Decimal("0"))

    @property
    def is_advance_order(self):
        # NOTA TEMPORAL PARA APRENDIZAJE: el horario solicitado y el avance de cocina
        # son conceptos separados. Esta propiedad conserva la clasificación original.
        # Borra esta nota después de leerla.
        if not self.requested_for or not self.created_at:
            return False
        return self.requested_for >= self.created_at + timedelta(hours=1)

    @property
    def timing_label(self):
        if self.is_advance_order:
            return f"Programado · {timezone.localtime(self.requested_for):%d/%m %H:%M}"
        return "Lo antes posible"


class OrderItem(models.Model):
    class ItemType(models.TextChoices):
        PACKAGE = "package", "Paquete"
        PRODUCT = "product", "Producto individual"

    class ChickenPiece(models.TextChoices):
        LEG = "leg", "Pierna"
        THIGH = "thigh", "Muslo"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    daily_menu = models.ForeignKey(
        DailyMenu, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="order_items",
    )
    item_type = models.CharField(max_length=20, choices=ItemType.choices, default=ItemType.PACKAGE)
    is_package_candidate = models.BooleanField(default=False)
    is_two_course = models.BooleanField(default=False)
    package = models.ForeignKey(
        MealPackage, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items"
    )
    package_name_snapshot = models.CharField(max_length=100, blank=True)
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="individual_order_items"
    )
    product_name_snapshot = models.CharField(max_length=150, blank=True)
    configuration_snapshot = models.JSONField(default=list, blank=True)
    configuration_signature = models.CharField(max_length=500, blank=True)
    customization_comment = models.CharField(max_length=150, blank=True)
    is_customized = models.BooleanField(default=False)
    first_course = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items_as_first_course"
    )
    first_course_name_snapshot = models.CharField(max_length=150, blank=True)
    second_course = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items_as_second_course"
    )
    second_course_name_snapshot = models.CharField(max_length=150, blank=True)
    main_course = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items_as_main_course"
    )
    main_course_name_snapshot = models.CharField(max_length=150, blank=True)
    chicken_piece = models.CharField(max_length=20, choices=ChickenPiece.choices, blank=True)
    with_water = models.BooleanField(default=False)
    water_name_snapshot = models.CharField(max_length=150, blank=True)
    water_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="order_items_as_water",
    )
    tortillas = models.BooleanField()
    bread = models.BooleanField(default=False)
    beans = models.BooleanField()
    beans_product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="order_items_as_beans",
    )
    egg_product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items_as_egg")
    egg_name_snapshot = models.CharField(max_length=150, blank=True)
    egg_price_snapshot = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    quantity = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])

    def __str__(self):
        if self.item_type == self.ItemType.PRODUCT:
            return f"{self.product_name_snapshot} × {self.quantity}"
        return f"{self.package_name_snapshot} × {self.quantity}"


class OrderStatusHistory(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_history")
    from_status = models.CharField(max_length=30, blank=True)
    to_status = models.CharField(max_length=30, choices=Order.Status.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="order_status_changes",
    )
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["changed_at"]

    def __str__(self):
        return f"{self.order} · {self.get_to_status_display()}"


class CoffeeSettlement(models.Model):
    operating_date = models.DateField(db_index=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    note = models.CharField(max_length=250, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-recorded_at",)


class TerminalCut(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: el corte agrupa los movimientos reales de una
    # terminal y un día. Es conciliación, no una segunda fuente de ventas o propinas.
    # Borra esta nota después de leerla.
    class Provider(models.TextChoices):
        CLOVER = "clover", "Clover"
        MERCADO_PAGO = "mercado_pago", "Mercado Pago"
        TRANSFER = "transfer", "Transferencias"

    class Status(models.TextChoices):
        OPEN = "open", "Abierto"
        CLOSED = "closed", "Cerrado"

    operating_date = models.DateField(default=timezone.localdate)
    provider = models.CharField(max_length=30, choices=Provider.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="terminal_cuts_closed",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-operating_date", "provider")
        constraints = [models.UniqueConstraint(
            fields=("operating_date", "provider"), name="unique_terminal_cut_date_provider",
        )]

    def __str__(self):
        return f"{self.get_provider_display()} · {self.operating_date:%d/%m/%Y}"


class TerminalMovement(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: consumption_amount no se almacena: siempre se
    # calcula del total menos propina, evitando datos contradictorios. Borra esta nota.
    cut = models.ForeignKey(TerminalCut, on_delete=models.CASCADE, related_name="movements")
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    tip_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    tip_recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="terminal_movements_received",
    )
    terminal_name_reference = models.CharField(max_length=150, blank=True)
    classification_color = models.CharField(max_length=32, blank=True)
    # NOTA TEMPORAL PARA APRENDIZAJE: esta posición permite que Caja acomode
    # manualmente los registros arrastrando una fila. Cero conserva el orden histórico
    # de los movimientos existentes hasta que alguien los reordene. Borra esta nota.
    display_position = models.PositiveIntegerField(default=0)
    order = models.ForeignKey(
        Order, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="terminal_movements",
    )
    table_account = models.ForeignKey(
        "tables.TableAccount", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="terminal_movements",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="terminal_movements_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("display_position", "created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("order",), condition=models.Q(order__isnull=False),
                name="unique_terminal_movement_order",
            ),
            models.UniqueConstraint(
                fields=("table_account",), condition=models.Q(table_account__isnull=False),
                name="unique_terminal_movement_table",
            ),
        ]

    @property
    def consumption_amount(self):
        return self.total_amount - self.tip_amount

    def __str__(self):
        return f"{self.cut} · ${self.total_amount}"


class CustomerDebt(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: el estado de cobro vive separado del estado
    # operativo. Un pedido puede estar Entregado y conservar aquí un saldo pendiente
    # sin alterar la bitácora de cocina o reparto. Borra esta nota después de leerla.
    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        PARTIAL = "partial", "Pago parcial"
        PAID = "paid", "Pagado"
        FORGIVEN = "forgiven", "Condonado"

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="debts")
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="customer_debt")
    original_amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    paid_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.PENDING, db_index=True)
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_debts_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("status", "-created_at")
        indexes = [models.Index(fields=("customer", "status"), name="debt_customer_status_idx")]

    @property
    def balance(self):
        return max(self.original_amount - self.paid_amount, 0)

    def __str__(self):
        return f"{self.customer} · {self.order.formatted_number} · ${self.balance}"


class CustomerDebtMovement(models.Model):
    # Cada cambio financiero queda como renglón independiente para conocer quién
    # registró un abono, condonó o reabrió la cuenta. Borra esta nota al leerla.
    class Action(models.TextChoices):
        PAYMENT = "payment", "Abono"
        # Pagado con el saldo a favor del cliente: no es dinero nuevo (entró a caja
        # al registrar el depósito), por eso no lleva método de pago ni cuenta en el
        # corte; `credit_movement` liga el renglón del saldo que lo pagó.
        CREDIT = "credit", "Pagado con saldo a favor"
        FORGIVE = "forgive", "Condonación"
        REOPEN = "reopen", "Reapertura"

    debt = models.ForeignKey(CustomerDebt, on_delete=models.CASCADE, related_name="movements")
    action = models.CharField(max_length=15, choices=Action.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    payment_method = models.CharField(max_length=20, choices=Order.PaymentMethod.choices, blank=True)
    credit_movement = models.OneToOneField(
        "CustomerCreditMovement", on_delete=models.PROTECT, null=True, blank=True,
        related_name="debt_movement",
    )
    note = models.CharField(max_length=250, blank=True)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_debt_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        return f"{self.debt} · {self.get_action_display()}"


class CustomerCreditMovement(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: espejo de CustomerDebtMovement, pero para
    # saldo a favor: un cliente deja un depósito adelantado (ej. $1000 un sábado) y
    # lo va consumiendo en varios pedidos a lo largo de la semana — por eso, a
    # diferencia de CustomerDebt, esto NO se ata 1 a 1 con un pedido (order es
    # opcional, sólo se llena en los renglones de tipo "redemption"). Cada renglón
    # es un movimiento permanente del ledger; el saldo actual vive cacheado en
    # Customer.credit_balance y se recalcula sumando/restando aquí, nunca editando
    # un renglón existente. Borra esta nota después de leerla.
    class Action(models.TextChoices):
        DEPOSIT = "deposit", "Depósito"
        REDEMPTION = "redemption", "Aplicado a pedido"
        REFUND = "refund", "Devolución"
        # El pedido bajó de total o se canceló: regresa al saldo lo que se había usado.
        ORDER_ADJUSTMENT = "order_adjust", "Regresado por ajuste del pedido"

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="credit_movements")
    order = models.ForeignKey(
        Order, on_delete=models.PROTECT, null=True, blank=True, related_name="credit_movements",
    )
    action = models.CharField(max_length=15, choices=Action.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    payment_method = models.CharField(max_length=20, choices=Order.PaymentMethod.choices, blank=True)
    note = models.CharField(max_length=250, blank=True)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_credit_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [models.Index(fields=("customer", "action"), name="credit_customer_action_idx")]

    def __str__(self):
        return f"{self.customer} · {self.get_action_display()} · ${self.amount}"


class CashRegisterCut(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: a diferencia de TerminalCut (uno por
    # proveedor y día, con "abierto"/"cerrado"), aquí sólo importa el resumen
    # del día completo — con cuánto se abrió la caja y cuánto se cerró en cada
    # tipo de ingreso. Los 4 importes se pueden editar en cualquier momento (no
    # hay un estado "cerrado" que los bloquee), porque el desarrollador pidió
    # poder corregirlos después si hace falta. Borra esta nota después de leerla.
    operating_date = models.DateField(unique=True, default=timezone.localdate)
    opening_cash = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    closing_cash = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    closing_card = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    closing_transfer = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="cash_register_cuts_updated",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-operating_date",)

    @property
    def total_income(self):
        return self.closing_cash + self.closing_card + self.closing_transfer

    def __str__(self):
        return f"Corte de caja · {self.operating_date}"


class CashRegisterExpense(models.Model):
    # NOTA TEMPORAL PARA APRENDIZAJE: varios egresos por día (pollo, pan, luz,
    # etc.), ligados al corte de ese día. Se pueden eliminar si hubo un error de
    # captura — no llevan la misma exigencia de auditoría que los movimientos de
    # saldo a favor/adeudo, son sólo gastos de caja chica. Borra esta nota.
    cut = models.ForeignKey(CashRegisterCut, on_delete=models.CASCADE, related_name="expenses")
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    concept = models.CharField(max_length=150)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="cash_register_expenses_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        return f"{self.concept} · ${self.amount}"


class OperationSettings(models.Model):
    """Ajustes generales de la operación (una sola fila, la edita Administrador)."""

    delivery_reminder_minutes = models.PositiveSmallIntegerField(
        "avisar antes de la hora de entrega (minutos)",
        default=10,
        validators=[MinValueValidator(1), MaxValueValidator(180)],
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )

    class Meta:
        verbose_name = "ajustes de operación"
        verbose_name_plural = "ajustes de operación"

    def __str__(self):
        return "Ajustes de operación"

    @classmethod
    def load(cls):
        settings_row, _ = cls.objects.get_or_create(pk=1)
        return settings_row
