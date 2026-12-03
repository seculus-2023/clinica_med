from django.urls import path

from . import views

app_name = 'internacao'

urlpatterns = [
    path('', views.mapa, name='mapa'),
    path('internados/', views.internados, name='internados'),
    path('internar/', views.internar, name='internar'),
    path('indicadores/', views.indicadores, name='indicadores'),
    path('<int:pk>/', views.detalhe, name='detalhe'),
    path('<int:pk>/editar/', views.editar, name='editar'),
    path('<int:pk>/transferir/', views.transferir, name='transferir'),
    path('<int:pk>/alta/', views.alta, name='alta'),
    path('<int:pk>/imprimir/', views.imprimir, name='imprimir'),
    path('leitos/<int:pk>/situacao/', views.leito_situacao, name='leito_situacao'),
]
urlpatterns += views.UnidadeCrud.urls('unidades')
urlpatterns += views.LeitoCrud.urls('leitos')
urlpatterns += [
    path('<int:pk>/prescrever/', views.prescrever, name='prescrever'),
    path('<int:pk>/checagem/', views.checagem, name='checagem'),
    path('medicacao/', views.painel_medicacao, name='medicacao'),
    path('dose/<int:pk>/checar/', views.dose_checar, name='dose_checar'),
    path('item/<int:pk>/sn/', views.item_sn, name='item_sn'),
    path('item/<int:pk>/suspender/', views.item_suspender, name='item_suspender'),
    path('prescricao/<int:pk>/imprimir/', views.prescricao_imprimir, name='prescricao_imprimir'),
]
urlpatterns += [
    path('<int:pk>/conta/', views.conta, name='conta'),
    path('<int:pk>/conta/acao/', views.conta_acao, name='conta_acao'),
    path('<int:pk>/conta/lancar/', views.conta_lancar, name='conta_lancar'),
    path('<int:pk>/conta/item/<int:item_pk>/', views.conta_item, name='conta_item'),
    path('<int:pk>/conta/imprimir/', views.conta_imprimir, name='conta_imprimir'),
    path('<int:pk>/solicitacao/', views.solicitacao_imprimir, name='solicitacao_imprimir'),
    path('contas/', views.contas, name='contas'),
]
urlpatterns += views.PrecoHospitalarCrud.urls('precos')
