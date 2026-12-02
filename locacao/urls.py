from django.urls import path

from . import views

app_name = 'locacao'

urlpatterns = [
    path('', views.painel, name='painel'),
    path('mapa/', views.mapa, name='mapa'),
    path('nova/', views.nova, name='nova'),
    path('preco/', views.preco, name='preco'),
    path('<int:pk>/', views.detalhe, name='detalhe'),
    path('<int:pk>/editar/', views.editar, name='editar'),
    path('<int:pk>/checklist/', views.checklist, name='checklist'),
    path('<int:pk>/consumo/', views.consumo, name='consumo'),
    path('<int:pk>/consumo/<int:item>/remover/', views.consumo_remover, name='consumo_remover'),
    path('<int:pk>/acao/<slug:nome>/', views.acao, name='acao'),
    path('sala/<int:pk>/composicao/', views.composicao, name='composicao'),
]
