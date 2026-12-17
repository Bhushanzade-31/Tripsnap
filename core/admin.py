from django.contrib import admin

from .models import Album, Face, Member, Person, Photo

admin.site.register([Album, Member, Person, Photo, Face])
