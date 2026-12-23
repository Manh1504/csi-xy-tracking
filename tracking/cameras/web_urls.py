from django.contrib.auth import views as auth
from django.urls import path
from . import feeds

app_name = "camera_web"

urlpatterns = [
    path("", feeds.feed_list, name="list"),
    path("add/", feeds.feed_edit, name="add"),
    path("<int:pk>/edit/", feeds.feed_edit, name="edit"),
    path("<int:pk>/delete/", feeds.feed_delete, name="delete"),
    path("login/", auth.LoginView.as_view(template_name="cameras/login.html"), name="login"),
    path("logout/", auth.LogoutView.as_view(next_page="dashboard"), name="logout"),
]
