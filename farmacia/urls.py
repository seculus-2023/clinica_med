from django.urls import path

from . import views

app_name = 'farmacia'

urlpatterns = [
    path('', views.painel, name='painel'),
    path('dispensar/', views.dispensar, name='dispensar'),
    path('dispensacoes/<int:pk>/', views.detalhe, name='detalhe'),
    path('dispensacoes/<int:pk>/comprovante/', views.comprovante, name='comprovante'),
    path('dispensacoes/<int:pk>/devolver/', views.devolver, name='devolver'),
    path('dispensacoes/<int:pk>/estornar/', views.estornar, name='estornar'),
    path('entrada/', views.entrada, name='entrada'),
    path('estoque/', views.estoque, name='estoque'),
    path('pacientes/<int:pk>/', views.paciente, name='paciente'),
    path('movimentacao/', views.movimentacao, name='movimentacao'),
    path('controlados/', views.controlados, name='controlados'),
    path('internacao/', views.internacao_lista, name='internacao'),
    path('internacao/prescricao/<int:pk>/', views.internacao_dispensar, name='internacao_dispensar'),
]
