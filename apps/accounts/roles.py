"""
Роли нашей команды — группы Django (все сотрудники `is_staff=True`).

- Суперадмин — `is_superuser`, группа не нужна: ему доступно всё (настройки, сотрудники, журнал, Django admin).
- Менеджер — заказы, платежи, чаты; пользователей и товары только просматривает. Видит цену дилера.
- Модератор — верификация (документы, чек-листы, значок), справочник, блокировка пользователей.
  Цену дилера НЕ видит.

Права разделов панели (`panel.section_*`) и особые права (`panel.view_dealer_price` …) описаны в
`apps/panel/models.py`. Применяются командой `python manage.py setup_roles` (идемпотентно, в entrypoint).
"""

MANAGER_GROUP = "Менеджер"
MODERATOR_GROUP = "Модератор"

MANAGER_PERMISSIONS = [
    # панель: разделы и особые права
    "panel.section_dashboard",
    "panel.section_orders",
    "panel.section_chats",
    "panel.section_finance",
    "panel.section_users",
    "panel.section_catalog",
    "panel.view_dealer_price",
    # пользователи и профили — только просмотр (нужны контакты для связи)
    "accounts.view_user",
    "accounts.view_supplierprofile",
    "accounts.view_dealerprofile",
    "core.view_district",
    "notifications.view_notification",
    # товары и справочник — только просмотр (менеджеру нужна цена дилера для сделки)
    "listings.view_listing",
    "listings.view_listingphoto",
    "catalog.view_category",
    "catalog.view_product",
    "catalog.view_grade",
    "catalog.view_catalogsuggestion",
    # заявки: просмотр, менеджер может закрыть заявку (статус)
    "procurement.view_demand",
    "procurement.change_demand",
    "procurement.view_demandoffer",
    # заказы: ведение заказа, смена статусов, приём платежей (без удаления)
    "orders.view_order",
    "orders.change_order",
    "orders.add_order",  # заказ по телефону
    "orders.view_payment",
    "orders.add_payment",
    "orders.view_orderstatuschange",
    # чат: менеджеры ведут диалоги
    "chat.view_conversation",
    "chat.view_message",
]

MODERATOR_PERMISSIONS = [
    # панель: разделы и особые права
    "panel.section_dashboard",
    "panel.section_verification",
    "panel.section_users",
    "panel.section_catalog",
    "panel.block_users",
    "panel.edit_catalog",
    # верификация: профили и документы
    "accounts.view_user",
    "accounts.view_supplierprofile",
    "accounts.change_supplierprofile",
    "accounts.view_dealerprofile",
    "accounts.change_dealerprofile",
    "accounts.view_verificationdocument",
    "core.view_district",
    "notifications.view_notification",
    # справочник: добавлять и править (удаление — только суперадмин)
    "catalog.view_unit",
    "catalog.add_unit",
    "catalog.change_unit",
    "catalog.view_category",
    "catalog.add_category",
    "catalog.change_category",
    "catalog.view_product",
    "catalog.add_product",
    "catalog.change_product",
    "catalog.view_grade",
    "catalog.add_grade",
    "catalog.change_grade",
    "catalog.view_catalogsuggestion",
    "catalog.change_catalogsuggestion",
    "catalog.view_catalogimage",
    "catalog.change_catalogimage",
    "catalog.view_prompttemplate",
    # товары дилеров — просмотр (цену дилера в панели модератор не видит)
    "listings.view_listing",
    "listings.view_listingphoto",
]

ROLES = {
    MANAGER_GROUP: MANAGER_PERMISSIONS,
    MODERATOR_GROUP: MODERATOR_PERMISSIONS,
}
