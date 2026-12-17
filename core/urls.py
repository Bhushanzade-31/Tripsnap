from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.home, name="home"),
    path("join/<str:code>/", v.join, name="join"),
    path("a/<uuid:aid>/", v.album_view, name="album"),
    path("a/<uuid:aid>/upload/", v.upload, name="upload"),
    path("a/<uuid:aid>/status/", v.status, name="status"),
    path("a/<uuid:aid>/find-me/", v.find_me, name="find_me"),
    path("a/<uuid:aid>/settings/", v.settings_view, name="settings"),
    path("a/<uuid:aid>/dedupe/", v.dedupe, name="dedupe"),
    path("a/<uuid:aid>/unlock/", v.unlock, name="unlock"),
    path("a/<uuid:aid>/zip/", v.download_zip, name="download_zip"),
    path("a/<uuid:aid>/img/<int:pid>/<str:kind>/", v.media, name="media"),
    path("a/<uuid:aid>/photo/<int:pid>/delete/", v.delete_photo, name="delete_photo"),
    path("a/<uuid:aid>/photo/<int:pid>/download/", v.download_photo, name="download_photo"),
    path("a/<uuid:aid>/face/<int:fid>/", v.face_crop, name="face_crop"),
    path("a/<uuid:aid>/person/<int:pid>/", v.person_action, name="person_action"),
]
