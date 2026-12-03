"""Фоновые задачи заявок: уведомления дилерам и снабженцам об автоподборе."""

from celery import shared_task

from . import services
from .models import Demand


@shared_task
def notify_dealers_about_demand(demand_id):
    demand = Demand.objects.filter(pk=demand_id).select_related("product__unit", "grade").first()
    return services.notify_dealers_about_demand(demand) if demand else 0


@shared_task
def notify_about_new_listing(listing_id):
    from apps.listings.models import Listing

    listing = Listing.objects.filter(pk=listing_id).first()
    return services.notify_about_new_listing(listing) if listing else None
