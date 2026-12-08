from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import StockAlert


@transaction.atomic
def sync_stock_alert(stock):
    """Open or resolve the current low-stock alert for one inventory bucket."""
    available = stock.available_quantity
    active = StockAlert.objects.select_for_update().filter(stock=stock, is_active=True).first()
    should_alert = stock.is_tracked and stock.initial_quantity > 0 and available <= stock.low_stock_threshold

    if should_alert:
        if active:
            if active.available_quantity != available:
                active.available_quantity = available
                active.save(update_fields=("available_quantity",))
            return active
        alert = StockAlert.objects.create(stock=stock, available_quantity=available)
        return alert

    if active:
        active.is_active = False
        active.resolved_at = timezone.now()
        active.save(update_fields=("is_active", "resolved_at"))
    return None


# ---------------------------------------------------------------- aviso de entrega próxima
# Sólo pedidos a futuro: su hora solicitada quedó al menos 30 min después de capturarse.
FUTURE_ORDER_MIN_LEAD = timedelta(minutes=30)
# Estados donde ya no tiene caso avisar: el pedido salió, se entregó o no sigue vivo.
REMINDER_EXCLUDED_STATUSES = (
    "draft", "out_for_delivery", "picked_up", "delivered", "canceled", "transferred",
)


def due_delivery_reminders(now=None):
    """Pedidos a futuro cuya hora de aviso ya llegó y nadie ha marcado como "Enterado".

    El aviso empieza `delivery_reminder_minutes` antes de la hora solicitada y sigue
    encendido (aunque la hora ya haya pasado) hasta que alguien lo marca como Enterado.
    Sólo se consideran horas del día de hoy para que un pedido viejo olvidado no parpadee
    para siempre.
    """
    from orders.models import OperationSettings, Order

    now = now or timezone.now()
    minutes = OperationSettings.load().delivery_reminder_minutes
    start_of_today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return list(
        Order.objects.annotate(lead=F("requested_for") - F("created_at"))
        .filter(
            requested_for__isnull=False,
            requested_for__gte=start_of_today,
            requested_for__lte=now + timedelta(minutes=minutes),
            lead__gte=FUTURE_ORDER_MIN_LEAD,
        )
        .exclude(status__in=REMINDER_EXCLUDED_STATUSES)
        .exclude(delivery_reminder_ack_for=F("requested_for"))
        .order_by("requested_for", "pk")
    )


@transaction.atomic
def acknowledge_delivery_reminder(order, user):
    from orders.models import Order

    order = Order.objects.select_for_update().get(pk=order.pk)
    order.delivery_reminder_ack_for = order.requested_for
    order.delivery_reminder_ack_by = user
    order.delivery_reminder_ack_at = timezone.now()
    order.save(update_fields=(
        "delivery_reminder_ack_for", "delivery_reminder_ack_by", "delivery_reminder_ack_at", "updated_at",
    ))
    return order
