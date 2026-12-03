from django.urls import path

from . import views

app_name = 'consultorio'

urlpatterns = [
    path('', views.fila, name='fila'),
    path('atendimentos/', views.historico, name='historico'),
    path('menu/', views.trocar_menu, name='trocar_menu'),
    path('agendamento/<int:ag_pk>/atender/', views.iniciar, name='iniciar'),
    path('agendamento/<int:ag_pk>/chamar/', views.chamar, name='chamar'),
    path('avulso/', views.avulso, name='avulso'),
    path('atendimento/<int:pk>/', views.atendimento, name='atendimento'),
    path('atendimento/<int:pk>/emitir/<str:tipo>/', views.emitir, name='emitir'),
    path('atendimento/<int:pk>/documento/<int:doc_pk>/excluir/', views.excluir, name='excluir'),
    path('atendimento/<int:pk>/imprimir/', views.imprimir, name='imprimir'),
]
