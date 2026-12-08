from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ADMIN, ORDER_TAKER, WAITER
from orders.models import OperationSettings, Order

from .services import due_delivery_reminders


class DeliveryReminderTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.taker = users.create_user(username="telefonista_aviso")
        self.taker.groups.add(Group.objects.get_or_create(name=ORDER_TAKER)[0])
        self.admin = users.create_user(username="admin_aviso")
        self.admin.groups.add(Group.objects.get_or_create(name=ADMIN)[0])
        self.waiter = users.create_user(username="mesero_aviso")
        self.waiter.groups.add(Group.objects.get_or_create(name=WAITER)[0])
        # Mediodía fijo para que las pruebas no dependan de la hora en que corren.
        self.now = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        self.number = 5000

    def order(self, *, created_minutes_before, requested_in, status=Order.Status.SCHEDULED, order_type=Order.OrderType.DELIVERY):
        """Pedido capturado `created_minutes_before` antes de ahora para dentro de `requested_in` min."""
        self.number += 1
        order = Order.objects.create(
            daily_number=self.number, operating_date=self.now.date(), order_type=order_type,
            source=Order.Source.INTERNAL, status=status, customer_name="Juan Pérez", total=100,
            created_by=self.taker, requested_for=self.now + timedelta(minutes=requested_in),
        )
        Order.objects.filter(pk=order.pk).update(created_at=self.now - timedelta(minutes=created_minutes_before))
        order.refresh_from_db()
        return order

    def due(self):
        return [order.pk for order in due_delivery_reminders(self.now)]

    def test_future_order_warns_ten_minutes_before_by_default(self):
        future = self.order(created_minutes_before=180, requested_in=10)
        later = self.order(created_minutes_before=180, requested_in=11)
        self.assertEqual(self.due(), [future.pk])
        self.assertNotIn(later.pk, self.due())

    def test_minutes_are_configurable(self):
        settings_row = OperationSettings.load()
        settings_row.delivery_reminder_minutes = 25
        settings_row.save()
        order = self.order(created_minutes_before=180, requested_in=25)
        self.assertEqual(self.due(), [order.pk])

    def test_orders_with_less_than_thirty_minutes_lead_never_warn(self):
        self.order(created_minutes_before=20, requested_in=5)  # 25 min de anticipación
        thirty = self.order(created_minutes_before=25, requested_in=5)  # justo 30 min
        self.assertEqual(self.due(), [thirty.pk])

    def test_pickup_orders_warn_too(self):
        pickup = self.order(created_minutes_before=120, requested_in=5, order_type=Order.OrderType.PICKUP)
        self.assertEqual(self.due(), [pickup.pk])

    def test_finished_or_drafted_orders_do_not_warn(self):
        for status in (Order.Status.DELIVERED, Order.Status.PICKED_UP, Order.Status.CANCELED,
                       Order.Status.OUT_FOR_DELIVERY, Order.Status.TRANSFERRED, Order.Status.DRAFT):
            self.order(created_minutes_before=120, requested_in=5, status=status)
        self.assertEqual(self.due(), [])

    def test_warning_stays_after_the_hour_until_acknowledged(self):
        late = self.order(created_minutes_before=240, requested_in=-20)
        self.assertEqual(self.due(), [late.pk])

    def test_acknowledge_turns_it_off_and_rescheduling_turns_it_on_again(self):
        order = self.order(created_minutes_before=180, requested_in=5)
        self.client.force_login(self.taker)
        response = self.client.post(
            reverse("notifications:delivery_reminder_ack", args=(order.pk,)), HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.json(), {"ok": True})
        order.refresh_from_db()
        self.assertEqual(order.delivery_reminder_ack_by, self.taker)
        self.assertEqual(self.due(), [])
        # El cliente lo pospone: nueva hora, el aviso vuelve a encenderse al llegar su momento.
        order.requested_for = self.now + timedelta(minutes=8)
        order.save(update_fields=("requested_for",))
        self.assertEqual(self.due(), [order.pk])

    def test_pending_endpoint_sends_reminders_to_admin_and_order_taker_only(self):
        order = self.order(created_minutes_before=180, requested_in=-1)
        # El endpoint usa la hora real; se acomoda el pedido para que esté vencido ahora.
        Order.objects.filter(pk=order.pk).update(
            requested_for=timezone.now() + timedelta(minutes=3), created_at=timezone.now() - timedelta(hours=2),
        )
        self.client.force_login(self.admin)
        reminders = self.client.get(reverse("notifications:notification_pending")).json()["reminders"]
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]["folio"], order.formatted_number)
        self.assertEqual(reminders[0]["type"], "Domicilio")
        self.client.force_login(self.waiter)
        self.assertEqual(self.client.get(reverse("notifications:notification_pending")).status_code, 403)
        response = self.client.post(reverse("notifications:delivery_reminder_ack", args=(order.pk,)))
        self.assertEqual(response.status_code, 403)

    def test_only_admin_can_change_the_minutes(self):
        url = reverse("internal_portal:settings")
        self.client.force_login(self.taker)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.post(url, {"delivery_reminder_minutes": "15"})
        self.assertRedirects(response, url)
        self.assertEqual(OperationSettings.load().delivery_reminder_minutes, 15)
        self.assertEqual(self.client.post(url, {"delivery_reminder_minutes": "0"}).status_code, 200)
        self.assertEqual(OperationSettings.load().delivery_reminder_minutes, 15)

    def test_screens_load_the_alert_container_for_admin_and_order_taker(self):
        self.client.force_login(self.taker)
        response = self.client.get(reverse("internal_portal:dashboard"))
        self.assertContains(response, "data-delivery-reminders")
        self.assertContains(response, "order-alert.js?v=2")
