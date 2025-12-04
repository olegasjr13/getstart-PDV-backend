# vendas/api/urls.py

from django.urls import path

from vendas.views.api.cancelar_venda_view import CancelarVendaView



app_name = "vendas_api"

urlpatterns = [
    # ... outras rotas de vendas ...

    path(
        "vendas/<uuid:venda_id>/cancelar/",
        CancelarVendaView.as_view(),
        name="cancelar-venda",
    ),
]
