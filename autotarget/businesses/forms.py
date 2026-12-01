from datetime import date, timedelta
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
QUICK_MIN_BUDGET = ad_settings.MIN_PERIOD_BUDGET
# ready-made periods, days; Direct's period budget lasts 2–90 days, so neither a day nor a year
PERIODS = [("7", "Неделя"), ("14", "2 недели"), ("30", "Месяц"), ("90", "3 месяца"), ("custom", "Свои даты")]


class SiteForm(forms.ModelForm):
    site_url = forms.URLField(
        label="Сайт или страница ВКонтакте",
        assume_scheme="https",  # "salon.ru" → https://salon.ru
        widget=forms.TextInput(attrs={"placeholder": "ваш-сайт.ru", "autofocus": True}),
    )

    mode = forms.ChoiceField(
        choices=Business.Mode.choices, initial=Business.Mode.AUTO, required=False, widget=forms.RadioSelect
    )
    city = forms.CharField(label="Где показывать", required=False, max_length=100)
    budget = forms.DecimalField(label="Бюджет на весь срок, ₽", required=False, min_value=0, decimal_places=0)
    period = forms.ChoiceField(label="Срок", choices=PERIODS, initial="30", required=False)
    start = forms.DateField(label="С", required=False)
    end = forms.DateField(label="По", required=False)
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
        """The same questions in both modes: the mode only decides how many screens the owner checks later."""
        data = super().clean()
        data["mode"] = data.get("mode") or Business.Mode.AUTO
        start, end = self._period(data)
        if start is None:
            return data
        days = (end - start).days + 1
        minimum = max(QUICK_MIN_BUDGET, ad_settings.MIN_DAILY_BUDGET * days)
        budget = data.get("budget")
        if budget is None or budget < minimum:
            self.add_error("budget", f"На этот срок — от {minimum:.0f} ₽, меньше Яндекс не примет")
        data["start"], data["end"] = start, end
        return data

    def _period(self, data) -> tuple[date | None, date | None]:
        today = date.today()
        if (data.get("period") or "30") != "custom":
            start = today + timedelta(days=1)  # like the defaults: from tomorrow
            return start, start + timedelta(days=int(data.get("period") or 30) - 1)
        start, end = data.get("start"), data.get("end")
        if not start or not end:
            self.add_error("end", "Укажите обе даты")
        elif start < today:
            self.add_error("start", "Начало — не раньше сегодняшнего дня")
        elif not ad_settings.MIN_DAYS <= (end - start).days + 1 <= ad_settings.MAX_DAYS:
            self.add_error("end", f"Срок — от {ad_settings.MIN_DAYS} до {ad_settings.MAX_DAYS} дней")
        else:
            return start, end
        return None, None

    def save(self, commit=True):
        business = super().save(commit=False)
        business.mode = self.cleaned_data["mode"]
        business.brief = {
            "city": self.cleaned_data["city"].strip(),
            "budget": str(self.cleaned_data["budget"].quantize(Decimal(1))),
            "start": self.cleaned_data["start"].isoformat(),
            "end": self.cleaned_data["end"].isoformat(),
            "result": self.cleaned_data.get("result") or "form",
        }
        if commit:
            business.save()
        return business
