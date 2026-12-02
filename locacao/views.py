from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.http import require_POST

from agenda.models import Recurso
from cadastros.models import Medico
from contas.crud import moeda
from contas.permissoes import acesso, tem_permissao

from . import services
from .forms import ComposicaoFormSet, LocacaoForm
from .models import ChecklistItem, Locacao
from .services import ErroLocacao


def _qs(request):
    return Locacao.objects.filter(clinica=request.clinica).select_related('recurso', 'medico')


@acesso('agenda')
def painel(request):
    hoje = timezone.localdate()
    ini_hoje, fim_hoje = services._intervalo_dia(hoje)
    aba = request.GET.get('aba') or 'proximas'
    qs = _qs(request)
    filtros = {k: request.GET.get(k, '') for k in ('recurso', 'medico', 'q')}
    if filtros['recurso'].isdigit():
        qs = qs.filter(Q(recurso_id=filtros['recurso']) | Q(equipamentos__recurso_id=filtros['recurso'])).distinct()
    if filtros['medico'].isdigit():
        qs = qs.filter(medico_id=filtros['medico'])
    if filtros['q']:
        qs = qs.filter(Q(finalidade__icontains=filtros['q']) | Q(medico__nome__icontains=filtros['q']))
    abas = {
        'solicitadas': qs.filter(status='solicitada').order_by('inicio'),
        'hoje': qs.filter(inicio__lt=fim_hoje, fim__gt=ini_hoje).exclude(status__in=('cancelada', 'recusada')),
        'proximas': qs.filter(status__in=('confirmada', 'em_uso'), fim__gte=timezone.now()).order_by('inicio'),
        'historico': qs.order_by('-inicio'),
    }
    mes_ini = hoje.replace(day=1)
    ativos = Locacao.objects.filter(clinica=request.clinica)
    k = {
        'solicitadas': ativos.filter(status='solicitada').count(),
        'hoje': ativos.filter(inicio__lt=fim_hoje, fim__gt=ini_hoje, status__in=('confirmada', 'em_uso')).count(),
        'preparo': ativos.filter(status='confirmada', preparo_ok_em__isnull=True,
                                 inicio__lt=timezone.now() + timedelta(days=2)).count(),
        'receita_mes': ativos.filter(status__in=('confirmada', 'em_uso', 'concluida'),
                                     inicio__date__gte=mes_ini).aggregate(s=Sum('valor'))['s'] or 0,
    }
    return render(request, 'locacao/painel.html', {
        'aba': aba, 'locacoes': abas.get(aba, abas['proximas'])[:200], 'k': k, 'f': filtros,
        'recursos': Recurso.objects.filter(clinica=request.clinica, aluguel=True),
        'medicos': Medico.objects.filter(clinica=request.clinica, ativo=True),
        'pode_editar': tem_permissao(request, 'agenda', 'editar')})


@acesso('agenda')
def mapa(request):
    """Ocupação do dia das salas e equipamentos de aluguel."""
    data = parse_date(request.GET.get('data', '')) or timezone.localdate()
    linhas = [{'recurso': r, 'faixas': services.ocupacao_do_dia(request.clinica, r, data)}
              for r in Recurso.objects.filter(clinica=request.clinica, aluguel=True, ativo=True)]
    return render(request, 'locacao/mapa.html', {'data': data, 'linhas': linhas,
                                                 'anterior': data - timedelta(days=1),
                                                 'seguinte': data + timedelta(days=1)})


def _form(request, loc):
    form = LocacaoForm(request.POST or None, instance=loc, clinica=request.clinica, initial={
        k: v for k, v in request.GET.items() if k in ('recurso', 'medico', 'inicio', 'fim', 'modalidade')})
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        if not obj.pk:
            obj.clinica = request.clinica
        try:
            services.salvar(obj, list(form.cleaned_data.get('equipamentos') or []), request.user,
                            confirmar_agora=form.cleaned_data.get('confirmar_agora', False))
        except ErroLocacao as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, f'Locação {obj.get_status_display().lower()}: {moeda(obj.valor)}.')
            return redirect('locacao:detalhe', obj.pk)
    recursos = Recurso.objects.filter(clinica=request.clinica, aluguel=True, ativo=True)
    return render(request, 'locacao/form.html', {'form': form, 'object': loc if loc.pk else None,
                                                 'recursos': recursos})


@acesso('agenda', 'editar')
def nova(request):
    return _form(request, Locacao(clinica=request.clinica))


@acesso('agenda', 'editar')
def editar(request, pk):
    loc = get_object_or_404(_qs(request), pk=pk)
    if loc.status not in ('solicitada', 'confirmada'):
        messages.error(request, 'Esta locação não pode mais ser alterada.')
        return redirect('locacao:detalhe', pk)
    return _form(request, loc)


def _produtos(request):
    from estoque.models import Produto
    return Produto.objects.filter(clinica=request.clinica, ativo=True)


@acesso('agenda')
def detalhe(request, pk):
    loc = get_object_or_404(_qs(request).select_related('confirmado_por', 'criado_por'), pk=pk)
    itens = list(loc.checklist.select_related('produto', 'conferido_por'))
    preparo = [i for i in itens if i.fase == 'preparo']
    devolucao = [i for i in itens if i.fase == 'devolucao']
    pend = lambda lista: sum(1 for i in lista if i.situacao == 'pendente')  # noqa: E731
    return render(request, 'locacao/detalhe.html', {
        'loc': loc, 'equipamentos': loc.equipamentos.select_related('recurso'),
        'preparo': preparo, 'devolucao': devolucao,
        'preparo_pend': pend(preparo), 'devolucao_pend': pend(devolucao),
        'preparo_ok': bool(preparo) and not pend(preparo), 'devolucao_ok': bool(devolucao) and not pend(devolucao),
        'preparo_aberto': loc.status == 'confirmada', 'devolucao_aberta': loc.status == 'em_uso',
        'consumos': loc.consumos.select_related('produto'), 'previstos': services.materiais_previstos(loc),
        'consumo_aberto': loc.status in ('em_uso', 'concluida') and not (
            loc.lancamento_materiais and loc.lancamento_materiais.status == 'pago'),
        'produtos': _produtos(request),
        'lancamentos': loc.lancamentos.all(), 'multa_prevista': services.multa_prevista(loc),
        'pode_editar': tem_permissao(request, 'agenda', 'editar')})


@acesso('agenda', 'editar')
@require_POST
def acao(request, pk, nome):
    loc = get_object_or_404(_qs(request), pk=pk)
    motivo = request.POST.get('motivo', '').strip()
    try:
        if nome == 'confirmar':
            services.confirmar(loc, request.user)
            messages.success(request, 'Locação confirmada: conta a receber e checklist gerados.')
        elif nome == 'recusar':
            services.recusar(loc, request.user, motivo)
            messages.success(request, 'Solicitação recusada.')
        elif nome == 'cancelar':
            aviso = services.cancelar(loc, request.user, motivo)
            messages.success(request, 'Locação cancelada. ' + aviso)
        elif nome == 'entregar':
            services.entregar(loc, request.user)
            messages.success(request, 'Sala entregue ao profissional.')
        elif nome == 'devolver':
            services.devolver(loc, request.user)
            messages.success(request, 'Devolução registrada. Locação concluída.')
        else:
            messages.error(request, 'Ação desconhecida.')
    except ErroLocacao as e:
        messages.error(request, str(e))
    return redirect('locacao:detalhe', pk)


@acesso('agenda', 'editar')
@require_POST
def checklist(request, pk):
    """Marca um ou vários itens do checklist (OK, com problema ou volta a pendente)."""
    loc = get_object_or_404(_qs(request), pk=pk)
    ids = request.POST.getlist('item')
    situacao = request.POST.get('situacao', 'ok')
    erros = 0
    for item in ChecklistItem.objects.filter(locacao=loc, pk__in=[i for i in ids if i.isdigit()]):
        try:
            services.marcar_item(item, situacao, request.user, request.POST.get(f'obs_{item.pk}', ''))
        except ErroLocacao as e:
            erros += 1
            messages.error(request, f'{item.descricao}: {e}')
    if ids and not erros:
        loc.refresh_from_db()
        if loc.status == 'confirmada' and loc.preparo_ok_em:
            messages.success(request, 'Checklist de preparo concluído: a sala está pronta.')
        else:
            messages.success(request, 'Checklist atualizado.')
    return redirect('locacao:detalhe', pk)


@acesso('agenda', 'editar')
def composicao(request, pk):
    recurso = get_object_or_404(Recurso, pk=pk, clinica=request.clinica)
    fs = ComposicaoFormSet(request.POST or None, instance=recurso, form_kwargs={'clinica': request.clinica})
    if request.method == 'POST' and fs.is_valid():
        for f in fs.forms:
            if f.cleaned_data and not f.cleaned_data.get('DELETE') and f.has_changed():
                f.instance.clinica = request.clinica
        fs.save()
        messages.success(request, 'Composição salva.')
        return redirect('locacao:composicao', pk)
    return render(request, 'locacao/composicao.html', {'recurso': recurso, 'fs': fs})


@acesso('agenda')
def preco(request):
    """Prévia do valor no formulário da recepção."""
    r = Recurso.objects.filter(clinica=request.clinica, pk=request.GET.get('recurso') or 0).first()
    ini, fim = parse_datetime(request.GET.get('inicio', '')), parse_datetime(request.GET.get('fim', ''))
    if not (r and ini and fim) or fim <= ini:
        return JsonResponse({'ok': False})
    ini, fim = [timezone.make_aware(d) if timezone.is_naive(d) else d for d in (ini, fim)]
    try:
        sala = services.calcular_valor(r, request.GET.get('modalidade', 'hora'), ini, fim)
    except ErroLocacao as e:
        return JsonResponse({'ok': False, 'erro': str(e)})
    loc = Locacao(clinica=request.clinica, recurso=r, inicio=ini, fim=fim,
                  modalidade=request.GET.get('modalidade', 'hora'))
    eqs = Recurso.objects.filter(clinica=request.clinica, pk__in=request.GET.getlist('eq'))
    extra = sum((services._valor_equipamento(e, loc) for e in eqs), Decimal('0'))
    try:
        desc = Decimal(request.GET.get('desconto', '0').replace('.', '').replace(',', '.') or '0')
    except InvalidOperation:
        desc = Decimal('0')
    conflito = services.conflito(request.clinica, r, ini, fim, excluir=request.GET.get('pk') or None)
    return JsonResponse({'ok': True, 'sala': moeda(sala), 'equipamentos': moeda(extra),
                         'total': moeda(max(sala + extra - desc, Decimal('0'))), 'conflito': conflito})


@acesso('agenda', 'editar')
@require_POST
def consumo(request, pk):
    """Registra materiais consumidos: linhas previstas (prod_<id>) + linha livre (produto_extra/qtd_extra)."""
    from estoque.models import Produto

    loc = get_object_or_404(_qs(request), pk=pk)
    produtos = {p.pk: p for p in Produto.objects.filter(clinica=request.clinica)}
    itens = []

    def qtd(valor):
        try:  # aceita "2", "1,5" ou "1.5"
            return Decimal((valor or '').strip().replace(',', '.') or '0')
        except InvalidOperation:
            return None

    for chave, valor in request.POST.items():
        if chave.startswith('prod_') and chave[5:].isdigit() and int(chave[5:]) in produtos:
            itens.append((produtos[int(chave[5:])], qtd(valor)))
    extra = request.POST.get('produto_extra', '')
    if extra.isdigit() and int(extra) in produtos:
        itens.append((produtos[int(extra)], qtd(request.POST.get('qtd_extra'))))
    if request.POST.get('nenhum'):
        itens = []
    if any(q is None or q < 0 for _, q in itens):
        messages.error(request, 'Quantidade inválida.')
        return redirect('locacao:detalhe', pk)
    try:
        avisos = services.registrar_consumo(loc, itens, request.user)
    except ErroLocacao as e:
        messages.error(request, str(e))
    else:
        loc.refresh_from_db()
        messages.success(request, f'Consumo registrado. Materiais cobrados: {moeda(loc.valor_materiais)}.'
                         if loc.valor_materiais else 'Consumo registrado (sem cobrança).')
        for a in avisos:
            messages.warning(request, a)
    return redirect('locacao:detalhe', pk)


@acesso('agenda', 'editar')
@require_POST
def consumo_remover(request, pk, item):
    from .models import ConsumoMaterial

    c = get_object_or_404(ConsumoMaterial, pk=item, locacao__pk=pk, clinica=request.clinica)
    try:
        services.remover_consumo(c)
        messages.success(request, f'{c.produto.nome} removido e devolvido ao estoque.')
    except ErroLocacao as e:
        messages.error(request, str(e))
    return redirect('locacao:detalhe', pk)
