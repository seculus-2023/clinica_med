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
