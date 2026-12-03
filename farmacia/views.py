from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from cadastros.importacao import decimal_br
from cadastros.models import Paciente
from contas.permissoes import acesso, tem_permissao
from documentos.models import Documento, ItemPrescricao
from estoque.models import MovimentoEstoque
from estoque.views import MovimentoCrud

from . import services
from .forms import DispensacaoForm, EntradaForm
from .models import Devolucao, Dispensacao, ItemDispensacao
from .services import ErroFarmacia

LOTE_AUTO = '__auto__'


def _pode_editar(request):
    return tem_permissao(request, 'farmacia', 'editar')


def _periodo(request, dias=30):
    hoje = timezone.localdate()
    ini = parse_date(request.GET.get('inicio', '') or '') or hoje - timedelta(days=dias)
    fim = parse_date(request.GET.get('fim', '') or '') or hoje
    return ini, fim


@acesso('farmacia')
def painel(request):
    hoje = timezone.localdate()
    c = request.clinica
    disp = Dispensacao.objects.filter(clinica=c)
    itens_mes = ItemDispensacao.objects.filter(dispensacao__clinica=c, dispensacao__status='concluida',
                                               dispensacao__data__date__gte=hoje.replace(day=1))
    produtos = services.produtos_farmacia(c)
    lotes = services.saldos_por_lote(c, produtos)
    vencendo = sum(1 for ls in lotes.values() for g in ls if g['dias'] is not None and g['dias'] <= 30)
    k = {
        'hoje': disp.filter(data__date=hoje, status='concluida').count(),
        'pacientes_mes': itens_mes.values('dispensacao__paciente').distinct().count(),
        'unidades_mes': itens_mes.aggregate(s=Sum('quantidade'))['s'] or 0,
        'abaixo': produtos.filter(saldo__lte=F('estoque_minimo')).count(),
        'vencendo': vencendo,
    }
    qs = disp.select_related('paciente', 'medico', 'usuario').annotate(n_itens=Count('itens'))
    f = {k_: request.GET.get(k_, '') for k_ in ('q', 'finalidade', 'status', 'inicio', 'fim')}
    if f['q']:
        termo = f['q'].strip()
        filtro = Q(paciente__nome__icontains=termo) | Q(paciente__cpf__icontains=termo)
        if termo.isdigit():
            filtro |= Q(numero=int(termo))
        qs = qs.filter(filtro)
    if f['finalidade']:
        qs = qs.filter(finalidade=f['finalidade'])
    if f['status']:
        qs = qs.filter(status=f['status'])
    if parse_date(f['inicio']):
        qs = qs.filter(data__date__gte=parse_date(f['inicio']))
    if parse_date(f['fim']):
        qs = qs.filter(data__date__lte=parse_date(f['fim']))
    from .internacao import prescricoes_ativas
    internacao_abertas = sum(1 for x in prescricoes_ativas(c) if x['situacao'] in ('pendente', 'parcial'))
    return render(request, 'farmacia/painel.html', {
        'internacao_abertas': internacao_abertas, 'k': k, 'f': f, 'dispensacoes': qs[:200], 'receitas': services.receitas_pendentes(c)[:15],
        'finalidades': Dispensacao.FINALIDADES, 'status': Dispensacao.STATUS, 'pode_editar': _pode_editar(request)})


# ------------------------------------------------------------------ saída (dispensação)
def _linhas_post(request):
    linhas = []
    for n in range(int(request.POST.get('n_linhas') or 0)):
        pid = request.POST.get(f'produto_{n}', '')
        if not pid.isdigit():
            continue
        lote = request.POST.get(f'lote_{n}', LOTE_AUTO)
        linhas.append({'produto_id': int(pid), 'lote': None if lote == LOTE_AUTO else lote,
                       'quantidade': decimal_br(request.POST.get(f'quantidade_{n}')),
                       'posologia': request.POST.get(f'posologia_{n}', '').strip(),
                       'valor_unitario': decimal_br(request.POST.get(f'valor_{n}')) or Decimal('0'),
                       'item_prescricao_id': request.POST.get(f'item_prescricao_{n}', '')})
    return linhas


@acesso('farmacia', 'editar')
def dispensar(request):
    c = request.clinica
    receita = None
    rid = request.POST.get('prescricao') or request.GET.get('receita')
    if rid and str(rid).isdigit():
        receita = Documento.objects.filter(clinica=c, pk=rid, tipo__in=('receita', 'receita_especial')).select_related(
            'paciente', 'medico').first()
    inicial = {'data': timezone.localtime().replace(second=0, microsecond=0)}
    pid = request.GET.get('paciente')
    if receita:
        inicial.update(paciente=receita.paciente_id, medico=receita.medico_id,
                       receita_data=timezone.localtime(receita.data).date())
    elif pid and pid.isdigit():
        inicial['paciente'] = int(pid)
    form = DispensacaoForm(request.POST or None, clinica=c, initial=inicial)
    produtos = list(services.produtos_farmacia(c).order_by('nome'))
    lotes = services.saldos_por_lote(c, produtos)
    por_id = {p.pk: p for p in produtos}

    if request.method == 'POST':
        linhas = _linhas_post(request)
        if form.is_valid():
            itens = []
            for ln in linhas:
                prod = por_id.get(ln['produto_id'])
                if prod is None:
                    continue
                ip = None
                if ln['item_prescricao_id'].isdigit() and receita:
                    ip = ItemPrescricao.objects.filter(pk=ln['item_prescricao_id'], documento=receita).first()
                itens.append({**ln, 'produto': prod, 'item_prescricao': ip})
            d = form.cleaned_data
            try:
                if receita and receita.paciente_id != d['paciente'].pk:
                    raise ErroFarmacia(f'A receita selecionada é de {receita.paciente}, não deste paciente.')
                disp = services.dispensar(
                    c, request.user, d['paciente'], itens, cobrar=d.get('cobrar'), prescricao=receita,
                    **{k: v for k, v in d.items() if k not in ('paciente', 'cobrar')})
            except ErroFarmacia as e:
                messages.error(request, str(e))
            else:
                messages.success(request, f'Dispensação nº {disp.numero} registrada e estoque baixado.')
                return redirect('farmacia:detalhe', disp.pk)
    else:
        linhas = []
        if receita:
            for s in services.itens_da_receita(c, receita):
                if s['produto']:
                    linhas.append({'produto_id': s['produto'].pk, 'lote': None, 'quantidade': s['quantidade'],
                                   'posologia': s['posologia'], 'valor_unitario': Decimal('0'),
                                   'item_prescricao_id': str(s['item'].pk)})
    total_linhas = max(5, len(linhas) + 2)
    while len(linhas) < total_linhas:
        linhas.append({'produto_id': None, 'lote': None, 'quantidade': None, 'posologia': '',
                       'valor_unitario': None, 'item_prescricao_id': ''})

    paciente = None
    pac_id = form['paciente'].value()
    if pac_id and str(pac_id).isdigit():
        paciente = Paciente.objects.filter(clinica=c, pk=pac_id).first()
    dados_js = {p.pk: {'nome': p.nome, 'unidade': p.unidade, 'saldo': str(p.saldo),
                       'controlado': services.eh_controlado(p),
                       'preco': str(p.medicamento.preco_maximo_consumidor or '') if p.medicamento_id else '',
                       'lotes': [{'lote': g['lote'], 'validade': g['validade'].strftime('%d/%m/%Y') if g['validade'] else '',
                                  'saldo': str(g['saldo']), 'vencido': g['vencido']} for g in lotes[p.pk]]}
                for p in produtos}
    return render(request, 'farmacia/dispensar.html', {
        'form': form, 'linhas': linhas, 'produtos': produtos, 'produtos_json': dados_js,
        'receita': receita, 'sugestao': services.itens_da_receita(c, receita) if receita else [],
        'paciente': paciente, 'lote_auto': LOTE_AUTO,
        'receitas_paciente': services.receitas_pendentes(c, 90, paciente)[:10] if paciente and not receita else [],
        'ultimas': paciente.dispensacoes.filter(status='concluida')[:5] if paciente else []})


def _get_disp(request, pk):
    return get_object_or_404(Dispensacao.objects.select_related('paciente', 'medico', 'prescricao', 'usuario',
                                                                'lancamento'), pk=pk, clinica=request.clinica)


@acesso('farmacia')
def detalhe(request, pk):
    disp = _get_disp(request, pk)
    itens = list(disp.itens.select_related('produto', 'item_prescricao').prefetch_related('devolucoes__usuario'))
    return render(request, 'farmacia/detalhe.html', {
        'd': disp, 'itens': itens, 'pode_editar': _pode_editar(request), 'hoje': timezone.localdate(),
        'devolucoes': Devolucao.objects.filter(item__dispensacao=disp).select_related('item__produto', 'usuario'),
        'pode_devolver': any(i.pode_devolver > 0 for i in itens)})


@acesso('farmacia')
def comprovante(request, pk):
    disp = _get_disp(request, pk)
    return render(request, 'farmacia/comprovante.html', {'d': disp, 'itens': disp.itens.select_related('produto')})


@acesso('farmacia', 'editar')
@require_POST
def devolver(request, pk):
    disp = _get_disp(request, pk)
    destino = request.POST.get('destino') if request.POST.get('destino') in ('estoque', 'descarte') else 'estoque'
    motivo = request.POST.get('motivo', '').strip()
    n = 0
    try:
        with transaction.atomic():
            for item in disp.itens.select_related('produto'):
                qtd = decimal_br(request.POST.get(f'dev_{item.pk}'))
                if qtd:
                    services.devolver(item, qtd, destino, request.user, motivo)
                    n += 1
    except ErroFarmacia as e:
        messages.error(request, str(e))
    else:
        if n:
            messages.success(request, f'Devolução registrada ({n} item(ns)) - '
                                      + ('estoque atualizado.' if destino == 'estoque' else 'destinado a descarte.'))
        else:
            messages.warning(request, 'Informe a quantidade devolvida de ao menos um item.')
    return redirect('farmacia:detalhe', disp.pk)


@acesso('farmacia', 'editar')
@require_POST
def estornar(request, pk):
    disp = _get_disp(request, pk)
    try:
        aviso = services.estornar(disp, request.user, request.POST.get('motivo', ''))
    except ErroFarmacia as e:
        messages.error(request, str(e))
    else:
        messages.success(request, 'Dispensação estornada: os medicamentos voltaram ao estoque.')
        if aviso:
            messages.warning(request, aviso)
    return redirect('farmacia:detalhe', disp.pk)


# ------------------------------------------------------------------ entrada
@acesso('farmacia', 'editar')
def entrada(request):
    form = EntradaForm(request.POST or None, clinica=request.clinica,
                       initial={'produto': request.GET.get('produto')})
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        obj.clinica, obj.tipo = request.clinica, 'entrada'
        MovimentoCrud.antes_salvar(request, obj, form)
        obj.save()
        messages.success(request, f'Entrada registrada: {obj.quantidade} {obj.produto.unidade} de {obj.produto.nome}'
                                  f' (lote {obj.lote}).' + (' Despesa lançada no contas a pagar.' if obj.lancamento_id
                                                            else ''))
        if request.POST.get('continuar'):
            return redirect('farmacia:entrada')
        return redirect('farmacia:estoque')
    recentes = MovimentoEstoque.objects.filter(
        clinica=request.clinica, tipo__in=('entrada', 'devolucao'),
        produto__in=services.produtos_farmacia(request.clinica)).select_related('produto', 'usuario', 'paciente')[:15]
    return render(request, 'farmacia/entrada.html', {'form': form, 'recentes': recentes})


# ------------------------------------------------------------------ estoque por lote
@acesso('farmacia')
def estoque(request):
    produtos = services.produtos_farmacia(request.clinica).order_by('nome')
    q = request.GET.get('q', '').strip()
    if q:
        produtos = produtos.filter(Q(nome__icontains=q) | Q(medicamento__principio_ativo__icontains=q) |
                                   Q(codigo__icontains=q))
    if request.GET.get('controlados'):
        produtos = produtos.filter(medicamento__controlado=True)
    produtos = list(produtos)
    lotes = services.saldos_por_lote(request.clinica, produtos)
    linhas = [{'p': p, 'lotes': lotes[p.pk], 'controlado': services.eh_controlado(p)} for p in produtos]
    if request.GET.get('situacao') == 'baixo':
        linhas = [ln for ln in linhas if ln['p'].abaixo_minimo]
    elif request.GET.get('situacao') == 'vencendo':
        linhas = [ln for ln in linhas if any(g['dias'] is not None and g['dias'] <= 60 for g in ln['lotes'])]
    return render(request, 'farmacia/estoque.html', {'linhas': linhas, 'f': request.GET,
                                                     'pode_editar': _pode_editar(request)})


# ------------------------------------------------------------------ paciente
@acesso('farmacia')
def paciente(request, pk):
    pac = get_object_or_404(Paciente, pk=pk, clinica=request.clinica)
    disp = pac.dispensacoes.filter(clinica=request.clinica).prefetch_related('itens__produto').select_related(
        'medico', 'usuario')
    resumo = {}
    for it in ItemDispensacao.objects.filter(dispensacao__paciente=pac, dispensacao__status='concluida').select_related(
            'produto').order_by('dispensacao__data'):
        r = resumo.setdefault(it.produto_id, {'produto': it.produto, 'dispensado': Decimal('0'),
                                              'devolvido': Decimal('0'), 'ultima': None})
        r['dispensado'] += it.quantidade
        r['devolvido'] += it.devolvido
        r['ultima'] = it.dispensacao.data
    for r in resumo.values():
        r['liquido'] = r['dispensado'] - r['devolvido']
    return render(request, 'farmacia/paciente.html', {
        'p': pac, 'dispensacoes': disp, 'resumo': sorted(resumo.values(), key=lambda r: r['produto'].nome),
        'receitas': services.receitas_pendentes(request.clinica, 90, pac), 'pode_editar': _pode_editar(request)})


# ------------------------------------------------------------------ relatórios
@acesso('farmacia')
def movimentacao(request):
    """Entradas e saídas de medicamentos por paciente no período."""
    ini, fim = _periodo(request)
    qs = ItemDispensacao.objects.filter(dispensacao__clinica=request.clinica, dispensacao__status='concluida',
                                        dispensacao__data__date__gte=ini, dispensacao__data__date__lte=fim)
    devs = Devolucao.objects.filter(clinica=request.clinica, data__gte=ini, data__lte=fim)
    prod = request.GET.get('produto', '')
    if prod.isdigit():
        qs, devs = qs.filter(produto_id=prod), devs.filter(item__produto_id=prod)
    pac = request.GET.get('paciente', '')
    if pac.isdigit():
        qs, devs = qs.filter(dispensacao__paciente_id=pac), devs.filter(item__dispensacao__paciente_id=pac)
    linhas = [{'data': timezone.localtime(i.dispensacao.data).date(), 'tipo': 'saida', 'item': i,
               'paciente': i.dispensacao.paciente, 'disp': i.dispensacao, 'quantidade': i.quantidade,
               'produto': i.produto, 'lote': i.lote, 'detalhe': i.dispensacao.get_finalidade_display()}
              for i in qs.select_related('produto', 'dispensacao__paciente')]
    linhas += [{'data': d.data, 'tipo': 'entrada' if d.destino == 'estoque' else 'descarte', 'item': d.item,
                'paciente': d.item.dispensacao.paciente, 'disp': d.item.dispensacao, 'quantidade': d.quantidade,
                'produto': d.item.produto, 'lote': d.item.lote,
                'detalhe': f'Devolução - {d.get_destino_display()}' + (f' ({d.motivo})' if d.motivo else '')}
               for d in devs.select_related('item__produto', 'item__dispensacao__paciente')]
    linhas.sort(key=lambda x: (x['data'], x['disp'].numero), reverse=True)
    por_produto = {}
    for ln in linhas:
        r = por_produto.setdefault(ln['produto'].pk, {'produto': ln['produto'], 'saida': Decimal('0'),
                                                       'entrada': Decimal('0'), 'descarte': Decimal('0'),
                                                       'pacientes': set()})
        r[ln['tipo']] += ln['quantidade']
        r['pacientes'].add(ln['paciente'].pk)
    return render(request, 'farmacia/movimentacao.html', {
        'linhas': linhas, 'inicio': ini, 'fim': fim, 'f': request.GET,
        'por_produto': sorted(por_produto.values(), key=lambda r: -r['saida']),
        'produtos': services.produtos_farmacia(request.clinica).order_by('nome'),
        'paciente_sel': Paciente.objects.filter(clinica=request.clinica, pk=pac).first() if pac.isdigit() else None})


@acesso('farmacia')
def controlados(request):
    hoje = timezone.localdate()
    mes = request.GET.get('mes') or f'{hoje:%Y-%m}'
    try:
        ini = parse_date(f'{mes}-01')
    except ValueError:
        ini = None
    ini = ini or hoje.replace(day=1)
    fim = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return render(request, 'farmacia/controlados.html', {
        'livro': services.livro_controlados(request.clinica, ini, fim), 'inicio': ini, 'fim': fim,
        'mes': f'{ini:%Y-%m}'})



# ------------------------------------------------------------------ internação
@acesso('farmacia')
def internacao_lista(request):
    from . import internacao as fi
    lista = fi.prescricoes_ativas(request.clinica)
    situacao = request.GET.get('situacao', 'abertas')
    if situacao == 'abertas':
        lista = [x for x in lista if x['situacao'] in ('pendente', 'parcial')]
    return render(request, 'farmacia/internacao.html', {
        'lista': lista, 'situacao': situacao, 'pode_editar': _pode_editar(request)})


@acesso('farmacia')
def internacao_dispensar(request, pk):
    from internacao.models import Prescricao
    from . import internacao as fi
    c = request.clinica
    p = get_object_or_404(Prescricao.objects.select_related('internacao__paciente', 'internacao__leito__unidade',
                                                            'medico'), clinica=c, pk=pk)
    produtos = list(services.produtos_farmacia(c).order_by('nome'))
    lotes = services.saldos_por_lote(c, produtos)
    por_id = {x.pk: x for x in produtos}
    for x in produtos:
        disponiveis = [g for g in lotes.get(x.pk, []) if not g['vencido']]
        x.disponivel = sum((g['saldo'] for g in disponiveis), Decimal('0'))
        x.validade_proxima = next((g['validade'] for g in disponiveis if g['validade']), None)
    linhas = fi.linhas(p)
    if request.method == 'POST':
        if not _pode_editar(request):
            raise PermissionDenied
        escolhas = []
        for ln in linhas:
            it = ln['item']
            pid = request.POST.get(f'produto_{it.pk}', '')
            ln['produto'] = por_id.get(int(pid)) if pid.isdigit() else None
            ln['quantidade'] = decimal_br(request.POST.get(f'quantidade_{it.pk}', '')) or Decimal('0')
            ln['marcado'] = bool(request.POST.get(f'dispensar_{it.pk}'))
            if ln['marcado']:
                escolhas.append({'item': it, 'produto': ln['produto'], 'quantidade': ln['quantidade'], 'lote': None})
        try:
            disp = fi.dispensar_prescricao(p, request.user, escolhas, request.POST.get('observacoes', ''))
        except ErroFarmacia as e:
            messages.error(request, str(e))
        else:
            messages.success(request, f'Dispensação nº {disp.numero} registrada para {p.internacao.paciente} '
                                      f'(leito {p.internacao.leito}) e estoque baixado.')
            return redirect('farmacia:detalhe', disp.pk)
    anteriores = p.dispensacoes.filter(status='concluida').prefetch_related('itens__produto')
    return render(request, 'farmacia/internacao_dispensar.html', {
        'p': p, 'i': p.internacao, 'linhas': linhas, 'produtos': produtos, 'anteriores': anteriores,
        'pode_editar': _pode_editar(request) and p.status == 'ativa' and p.internacao.ativa})
