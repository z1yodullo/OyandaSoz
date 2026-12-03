"""
Таблицы панели: сортировка по колонкам, пагинация и запоминание фильтров (в сессии).

    state = ListState(request, "orders", sorts={"date": "created_at", "total": "client_total_value"},
                      default_sort="-date", filters=("status", "manager", "q"))
    qs = state.apply_sort(Order.objects.filter(...))
    page = state.paginate(qs)

В шаблоне: {% include "panel/includes/sort_th.html" with state=state key="date" label="Дата" %}
и {% include "panel/includes/pager.html" with page=page state=state %}.
Сортировка — только по разрешённым ключам (в ORDER BY не попадает пользовательский ввод).
"""

from urllib.parse import urlencode

from django.core.paginator import Paginator

SESSION_PREFIX = "panel_list:"


class ListState:
    def __init__(self, request, key: str, *, sorts: dict, default_sort: str, filters=(), per_page: int = 25):
        self.request = request
        self.sorts = sorts
        self.filters = tuple(filters)
        self.per_page = per_page
        session_key = f"{SESSION_PREFIX}{key}"
        params = request.GET

        if params.get("reset"):
            request.session.pop(session_key, None)
            params = {}
        saved = request.session.get(session_key, {})
        # GET главнее сохранённого; если в GET нет ни фильтров, ни сортировки — берём сохранённые
        own = {k: params.get(k, "") for k in (*self.filters, "sort") if k in params}
        current = own if own else saved
        self.values = {k: str(current.get(k, "")).strip() for k in self.filters}
        sort = current.get("sort") or default_sort
        if sort.lstrip("-") not in sorts:
            sort = default_sort
        self.sort = sort
        request.session[session_key] = {**{k: v for k, v in self.values.items() if v}, "sort": self.sort}

    # --- сортировка ---
    @property
    def sort_key(self) -> str:
        return self.sort.lstrip("-")

    @property
    def descending(self) -> bool:
        return self.sort.startswith("-")

    def apply_sort(self, queryset):
        field = self.sorts[self.sort_key]
        order = f"-{field}" if self.descending else field
        return queryset.order_by(order, "-pk")

    def sort_link(self, key: str) -> str:
        """Ссылка на заголовок колонки: повторный клик меняет направление."""
        # первый клик — по убыванию (новые/крупные сверху), повторный — по возрастанию и обратно
        new = key if (self.sort_key == key and self.descending) else f"-{key}"
        return "?" + urlencode({**self.active_filters, "sort": new})

    # --- фильтры ---
    @property
    def active_filters(self) -> dict:
        return {k: v for k, v in self.values.items() if v}

    def get(self, name: str) -> str:
        return self.values.get(name, "")

    def query_for_page(self, number: int) -> str:
        return "?" + urlencode({**self.active_filters, "sort": self.sort, "page": number})

    # --- пагинация ---
    def paginate(self, queryset):
        return Paginator(queryset, self.per_page).get_page(self.request.GET.get("page"))
