"""Contracts between pipeline steps and the LLM. The JSON schema of these models is sent to the model as is."""

from typing import Literal

from pydantic import BaseModel, Field

SOURCE = "URL страницы-источника из списка источников; null, если это вывод, а не факт из источника"


class Fact(BaseModel):
    text: str
    source: str | None = Field(description=SOURCE)

    @property
    def is_assumption(self) -> bool:
        return self.source is None


class Service(BaseModel):
    name: str
    price: str | None = Field(description="Цена дословно как в источнике, например «от 1 500 ₽»; null, если цены нет")
    source: str | None = Field(description=SOURCE)


Goal = Literal["call", "form", "messenger", "booking", "purchase", "visit"]


class BusinessProfile(BaseModel):
    name: str = Field(description="Название бизнеса, как его называют клиенты")
    activity: Fact = Field(description="Чем занимается бизнес, одним-двумя предложениями")
    services: list[Service] = Field(description="Услуги или товары, которые стоит рекламировать, до 15 штук")
    city: Fact | None = Field(description="Город, где работает бизнес")
    address: Fact | None = Field(description="Адрес или район; null, если не указан")
    service_area: Fact = Field(description="Где обслуживают клиентов: на месте, выезд, доставка, онлайн")
    audience: list[Fact] = Field(description="Кто клиенты, 2–4 пункта")
    advantages: list[Fact] = Field(description="Чем бизнес лучше других, 2–6 пунктов, только конкретика")
    not_offered: list[Fact] = Field(
        description="Чего бизнес НЕ делает, хотя люди часто ищут это вместе с его услугами (обучение, выезд на дом, "
        "продажа материалов, вакансии, бесплатно). Только то, о чём источники молчат или что прямо исключено"
    )
    suggested_goals: list[Goal] = Field(description="Какие действия клиента считать результатом рекламы")
