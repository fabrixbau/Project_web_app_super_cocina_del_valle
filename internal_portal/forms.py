from django import forms

from orders.models import OperationSettings


class OperationSettingsForm(forms.ModelForm):
    class Meta:
        model = OperationSettings
        fields = ("delivery_reminder_minutes",)
        labels = {"delivery_reminder_minutes": "Avisar antes de la hora de entrega"}
        widgets = {"delivery_reminder_minutes": forms.NumberInput(attrs={"min": 1, "max": 180, "inputmode": "numeric"})}
