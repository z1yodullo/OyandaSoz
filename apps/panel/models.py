"""
Права панели управления. Таблицы нет — модель нужна только как «владелец» permissions:
доступ к разделам (`section_*`) и особые действия. Раздаются группам в `apps/accounts/roles.py`.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _


class PanelAccess(models.Model):
    class Meta:
        managed = False
        default_permissions = ()
        verbose_name = _("доступ к панели")
        permissions = [
            ("section_dashboard", _("Панель: главная")),
            ("section_orders", _("Панель: заказы")),
            ("section_verification", _("Панель: верификация")),
            ("section_users", _("Панель: пользователи")),
            ("section_catalog", _("Панель: товары и справочник")),
            ("section_chats", _("Панель: чаты")),
            ("section_finance", _("Панель: финансы")),
            ("section_audit", _("Панель: журнал действий")),
            ("section_settings", _("Панель: настройки")),
            ("view_dealer_price", _("Видит цену дилера")),
            ("view_revenue", _("Видит доход и наценку за период")),
            ("block_users", _("Блокирует пользователей")),
            ("edit_catalog", _("Правит справочник")),
            ("view_all_cash", _("Видит все кассы, долги и акты по всем заказам")),
        ]
