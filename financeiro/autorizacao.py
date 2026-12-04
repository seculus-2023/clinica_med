"""Autorização de pagamentos: despesas acima do limite da clínica só são baixadas depois de autorizadas."""
from django.contrib import messages
from django.utils import timezone

from contas.crud import moeda

from .models import AutorizacaoPagamento


def pode_autorizar(request):
    if request.user.is_superuser:
        return True
    vinculo = getattr(request, 'vinculo', None)
    return bool(vinculo and vinculo.ativo and vinculo.autoriza_pagamentos)


def exige_autorizacao(clinica, lan):
    limite = clinica.limite_pagamento or 0
    return lan.tipo == 'despesa' and limite > 0 and lan.valor > limite


def autorizacao_valida(lan):
    return lan.autorizacoes.filter(status='autorizado', valor__gte=lan.valor).exists()


def liberar_baixa(request, lan):
    """True se a despesa pode ser baixada agora. Senão registra o pedido de autorização e avisa o usuário.

    Quem autoriza pagamentos baixa direto; a baixa fica registrada como autorizada por ele (aparece no relatório).
    """
    if not exige_autorizacao(request.clinica, lan) or autorizacao_valida(lan):
        return True
    limite = request.clinica.limite_pagamento
    if pode_autorizar(request):
        agora = timezone.now()
        AutorizacaoPagamento.objects.filter(lancamento=lan, status='pendente').update(
            status='autorizado', valor=lan.valor, limite=limite, decidido_por=request.user, decidido_em=agora,
            atualizado_em=agora)
        if not autorizacao_valida(lan):
            AutorizacaoPagamento.objects.create(
                clinica=request.clinica, lancamento=lan, valor=lan.valor, limite=limite, status='autorizado',
                solicitado_por=request.user, decidido_por=request.user, decidido_em=agora,
                observacao='Baixa feita pelo próprio autorizador.')
        return True
    pedido = AutorizacaoPagamento.objects.filter(lancamento=lan, status='pendente').first()
    if pedido:
        if pedido.valor != lan.valor:
            pedido.valor, pedido.limite = lan.valor, limite
            pedido.save(update_fields=['valor', 'limite', 'atualizado_em'])
        messages.warning(request, f'"{lan.descricao}" ({moeda(lan.valor)}) já aguarda autorização de pagamento.')
    else:
        AutorizacaoPagamento.objects.create(clinica=request.clinica, lancamento=lan, valor=lan.valor, limite=limite,
                                            solicitado_por=request.user)
        messages.warning(request, f'"{lan.descricao}" ({moeda(lan.valor)}) passa do limite de {moeda(limite)}: '
                                  'pedido de autorização enviado. Baixe novamente depois de autorizado.')
    return False


# ------------------------------------------------------------------ tela de autorização
from django.core.exceptions import PermissionDenied  # noqa: E402
from django.shortcuts import get_object_or_404, redirect, render  # noqa: E402
from django.views.decorators.http import require_POST  # noqa: E402

from contas.permissoes import acesso  # noqa: E402


@acesso('financeiro')
def autorizacoes(request):
    base = AutorizacaoPagamento.objects.filter(clinica=request.clinica).select_related(
        'lancamento__categoria', 'solicitado_por', 'decidido_por')
    return render(request, 'financeiro/autorizacoes.html', {
        'pendentes': base.filter(status='pendente').order_by('criado_em'),
        'historico': base.exclude(status='pendente').order_by('-decidido_em')[:50],
        'pode_autorizar': pode_autorizar(request), 'limite': request.clinica.limite_pagamento})


@acesso('financeiro')
@require_POST
def autorizacao_decidir(request, pk):
    if not pode_autorizar(request):
        raise PermissionDenied
    a = get_object_or_404(AutorizacaoPagamento.objects.select_related('lancamento'), pk=pk,
                          clinica=request.clinica, status='pendente')
    autorizar = request.POST.get('acao') == 'autorizar'
    a.status = 'autorizado' if autorizar else 'negado'
    a.valor = a.lancamento.valor
    a.decidido_por, a.decidido_em = request.user, timezone.now()
    a.observacao = request.POST.get('observacao', '').strip()[:250]
    a.save()
    if autorizar:
        messages.success(request, f'Pagamento "{a.lancamento.descricao}" ({moeda(a.valor)}) autorizado em '
                                  f'{timezone.localtime(a.decidido_em):%d/%m/%Y %H:%M}. Já pode ser baixado.')
    else:
        messages.info(request, f'Pagamento "{a.lancamento.descricao}" negado.')
    return redirect('financeiro:autorizacoes')
