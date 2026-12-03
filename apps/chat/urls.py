from django.urls import path

from . import views

app_name = "chat"

urlpatterns = [
    path("chat/", views.client_chat, name="client"),
    path("team/chats/", views.team_list, name="team_list"),
    path("team/chats/<int:pk>/", views.team_detail, name="team_detail"),
    path("team/chats/<int:pk>/assign/", views.team_assign, name="team_assign"),
]
