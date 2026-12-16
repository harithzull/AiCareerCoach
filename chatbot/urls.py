from django.urls import path
from . import views

app_name = "chatbot"

urlpatterns = [
    path("", views.chat_page, name="chat"),
    path("threads/", views.create_thread, name="create_thread"),
    path("<uuid:thread_id>/", views.chat_page, name="thread"),
    path("<uuid:thread_id>/stream/", views.stream_message, name="stream_message"),
    path("<uuid:thread_id>/delete/", views.delete_thread, name="delete_thread"),
    # Backward-compatible JSON endpoints
    path("message/", views.send_message, name="send_message"),
    path("clear/", views.clear_chat, name="clear"),
]
