from django.urls import path

from . import views


app_name = "businesses"

urlpatterns = [
    path("<slug:slug>/rating/", views.rate_business, name="rate"),
    path("<slug:slug>/transfer/", views.transfer_business, name="transfer"),
    path("<slug:slug>/transfer/request/", views.request_business_transfer, name="request_transfer"),
    path("<slug:slug>/transfer/<int:transfer_id>/resolve/", views.resolve_business_transfer, name="resolve_transfer"),

    path(
        "create/",
        views.business_create,
        name="create",
    ),
    path(
        "my/businesses/",
        views.my_businesses,
        name="my_businesses",
    ),
    path(
        "<slug:slug>/grow/",
        views.grow_business,
        name="grow",
    ),
    path(
        "<slug:slug>/delete/",
        views.business_delete,
        name="delete",
    ),
    path(
        "<slug:slug>/edit/",
        views.business_edit,
        name="edit",
    ),
    path(
        "<slug:slug>/fan/",
        views.toggle_business_fan,
        name="toggle_fan",
    ),
    path(
        "<slug:slug>/update/new/",
        views.publish_business_update,
        name="publish_update",
    ),

    path(
        "<slug:slug>/update/<int:update_id>/delete/",
        views.delete_business_update,
        name="delete_update",
    ),

    path(
        "<slug:slug>/gallery/upload/",
        views.upload_business_media,
        name="upload_media",
    ),

    path(
        "<slug:slug>/gallery/delete/",
        views.delete_business_media,
        name="delete_media",
    ),

    path(
        "<slug:slug>/",
        views.business_detail,
        name="detail",
    ),
]
