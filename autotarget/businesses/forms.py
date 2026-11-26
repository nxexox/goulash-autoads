from decimal import Decimal

from django import forms

from . import ad_settings
from .models import Business

# quick mode: what the owner calls a result → profile goal actions, in order of preference
RESULTS = {
    "call": ("Звонки", ["call"]),
    "form": ("Заявки и сообщения", ["form", "booking", "messenger"]),
    "visit": ("Переходы на сайт", []),
}
QUICK_MIN_BUDGET = ad_settings.MIN_PERIOD_BUDGET  # less than a month's minimum runs for fewer days (quick_settings)


class SiteForm(forms.ModelForm):
    site_url = forms.URLField(
        label="Адрес сайта",
        assume_scheme="https",  # "salon.ru" → https://salon.ru
        widget=forms.TextInput(attrs={"placeholder": "ваш-сайт.ru", "autofocus": True}),
    )

    mode = forms.ChoiceField(
        choices=Business.Mode.choices, initial=Business.Mode.AUTO, required=False, widget=forms.RadioSelect
    )
    city = forms.CharField(label="Где показывать", required=False, max_length=100)
    budget = forms.DecimalField(label="Бюджет, ₽", required=False, min_value=0, decimal_places=0)
    result = forms.ChoiceField(
        label="Что считать результатом",
        choices=[(k, title) for k, (title, _) in RESULTS.items()],
        initial="form",
        required=False,
        widget=forms.RadioSelect,
    )

    class Meta:
        model = Business
        fields = ["site_url", "ad_account"]
        labels = {"ad_account": "В каком кабинете Директа запускать рекламу"}

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        accounts = user.ad_accounts.order_by("connected_at")
        self.fields["ad_account"].queryset = accounts
        self.fields["ad_account"].required = True
        self.fields["ad_account"].empty_label = None
        self.fields["ad_account"].initial = self.initial.get("ad_account") or accounts.first()

    def clean(self):
        data = super().clean()
        data["mode"] = data.get("mode") or Business.Mode.EXPERT  # no choice sent (no quick answers): step by step
        if data.get("mode") == Business.Mode.AUTO:
            budget = data.get("budget")
            if budget is None or budget < QUICK_MIN_BUDGET:
                self.add_error("budget", f"Бюджет — от {QUICK_MIN_BUDGET:.0f} ₽, меньше Яндекс не примет")
        return data

    def save(self, commit=True):
        business = super().save(commit=False)
        business.mode = self.cleaned_data["mode"]
        if business.mode == Business.Mode.AUTO:
            business.brief = {
                "city": self.cleaned_data["city"].strip(),
                "budget": str(self.cleaned_data["budget"].quantize(Decimal(1))),
                "result": self.cleaned_data.get("result") or "form",
            }
        if commit:
            business.save()
        return business
