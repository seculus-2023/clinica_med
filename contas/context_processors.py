from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import Clinica, Lembrete
from .permissoes import mapa_permissoes, medico_consultorio, usa_menu_medico


def clinica(request):
    ctx = {'PWA_VERSAO': settings.PWA_VERSAO}
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return ctx
    ctx['perm'] = mapa_permissoes(request)
    ctx['acesso_consultorio'] = medico_consultorio(request) is not None
    # médico liberado usa o menu próprio, salvo se pediu o menu completo da clínica
    ctx['modo_medico'] = usa_menu_medico(request) and not request.session.get('menu_completo')
    ctx['menu_medico_disponivel'] = usa_menu_medico(request)
    ctx['tem_outros_modulos'] = any(v != 'nenhum' for m, v in ctx['perm'].items() if m != 'consultorio')
    if request.user.is_superuser:
        ctx['minhas_clinicas'] = Clinica.objects.filter(ativa=True)
    else:
        ctx['minhas_clinicas'] = Clinica.objects.filter(
            vinculos__usuario=request.user, vinculos__ativo=True, ativa=True)
    if getattr(request, 'clinica', None):
        pend = Lembrete.objects.filter(
            clinica=request.clinica, concluido=False, data_hora__lte=timezone.now()
        ).filter(Q(usuario=request.user) | Q(usuario__isnull=True))
        ctx['lembretes_pendentes'] = list(pend[:8])
        ctx['lembretes_total'] = pend.count()
        if request.clinica.limite_pagamento and ctx['perm'].get('financeiro', 'nenhum') != 'nenhum':
            from financeiro.autorizacao import pode_autorizar
            if pode_autorizar(request):
                from financeiro.models import AutorizacaoPagamento
                ctx['autorizacoes_pendentes'] = AutorizacaoPagamento.objects.filter(
                    clinica=request.clinica, status='pendente').count()
    return ctx
