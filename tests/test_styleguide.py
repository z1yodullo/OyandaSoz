"""Страница-образец стиля /styleguide/ — только суперадмину."""

import pytest
from django.urls import reverse

URL = reverse("core:styleguide")


@pytest.mark.django_db
def test_anonymous_goes_to_login(client):
    response = client.get(URL)
    assert response.status_code == 302 and "login" in response["Location"]


@pytest.mark.parametrize("who", ["supplier", "dealer", "manager", "moderator"])
def test_others_get_404(client, request, who):
    client.force_login(request.getfixturevalue(who))
    assert client.get(URL).status_code == 404


def test_superadmin_sees_styleguide(client, superuser):
    client.force_login(superuser)
    response = client.get(URL)
    assert response.status_code == 200
    html = response.content.decode()
    for part in ("btn btn-primary", "btn btn-secondary", "btn btn-tertiary", "btn btn-danger", 'class="table"',
                 "level-novice", "level-experienced", "level-expert"):
        assert part in html
    assert 'class="dark surface' in html  # колонка тёмной темы
    # образец текста с таджикскими буквами (проверка cyrillic-ext)
    assert "Ҳамаи маводҳои сохтмонӣ дар як ҷо" in html
