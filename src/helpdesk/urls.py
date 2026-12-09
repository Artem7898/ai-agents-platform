from django.urls import path

from .views import events

urlpatterns = [path("<uuid:source_id>/events/", events, name="local-helpdesk-events")]
