from django.urls import path

from . import views

app_name = 'escala'

urlpatterns = [
    path('', views.escalas, name='escalas'),
    path('<int:pk>/', views.grade, name='grade'),
    path('<int:pk>/imprimir/', views.imprimir, name='imprimir'),
    path('plantao/', views.plantao, name='plantao'),
    path('alocacao/<int:pk>/', views.alocacao_acao, name='alocacao_acao'),
    path('minha/', views.minha, name='minha'),
    path('minha/trocar/<int:pk>/', views.trocar, name='trocar'),
    path('trocas/', views.trocas, name='trocas'),
    path('trocas/<int:pk>/', views.troca_acao, name='troca_acao'),
    path('horas/', views.horas, name='horas'),
    *views.ProfissionalCrud.urls('profissionais'),
    *views.TurnoCrud.urls('turnos'),
    *views.SetorCrud.urls('setores'),
]
