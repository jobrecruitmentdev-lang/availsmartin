"""
URL configuration for AvailSmart project.
Routes user panel at '/' and dynamic admin portal at '/<active_slug>/'.
"""
from availsmart.urlconf_loader import build_urlpatterns
from dashboard.portal_config import get_active_admin_slug

urlpatterns = build_urlpatterns(get_active_admin_slug())
