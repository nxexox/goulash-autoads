from django import forms

from .models import Business


class SiteForm(forms.ModelForm):
    site_url = forms.URLField(
        label="Адрес сайта",
        assume_scheme="https",  # "salon.ru" → https://salon.ru
        widget=forms.TextInput(attrs={"placeholder": "ваш-сайт.ru", "autofocus": True}),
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
