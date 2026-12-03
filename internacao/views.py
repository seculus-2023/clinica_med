from datetime import datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from cadastros.models import Medico, Paciente
from contas.crud import Crud
from contas.permissoes import acesso, tem_permissao

from . import services
from .forms import AltaForm, BloqueioForm, InternacaoForm, LeitoForm, TransferenciaForm, UnidadeForm
from .models import Internacao, Leito, Unidade
from .services import ErroInternacao


def _pode_editar(request):
    return tem_permissao(request, 'internacao', 'editar')


@acesso('internacao')
def mapa(request):
    unidades = services.mapa(request.clinica)
    from escala.services import em_servico
    equipe = {}
    for a in em_servico(request.clinica):
        if a.escala.setor.unidade_id:
            equipe.setdefault(a.escala.setor.unidade_id, []).append(a)
    for u in unidades:
        u['equipe'] = equipe.get(u['unidade'].pk, [])
    todos = [lt for u in unidades for lt in u['leitos']]
    ativas = Internacao.objects.filter(clinica=request.clinica, status='ativa')
    hoje = timezone.localdate()
    k = services.resumo_leitos(todos)
    k.update({
        'internados': ativas.count(),
        'admissoes_hoje': Internacao.objects.filter(clinica=request.clinica, data_admissao__date=hoje).count(),
        'altas_hoje': Internacao.objects.filter(clinica=request.clinica, data_saida__date=hoje).count(),
        'previsao_hoje': ativas.filter(previsao_alta__lte=hoje).count(),
    })
    return render(request, 'internacao/mapa.html', {
        'unidades': unidades, 'k': k, 'pode_editar': _pode_editar(request), 'status': Leito.STATUS,
        'bloqueio_form': BloqueioForm()})


@acesso('internacao')
def internados(request):
    f = {c: request.GET.get(c, '') for c in ('q', 'unidade', 'medico', 'situacao', 'inicio', 'fim')}
    qs = (Internacao.objects.filter(clinica=request.clinica)
          .select_related('paciente', 'medico', 'leito__unidade', 'operadora'))
    situacao = f['situacao'] or 'ativa'
    if situacao in ('ativa', 'encerrada'):
        qs = qs.filter(status=situacao)
    if situacao == 'encerrada':
        ini, fim = parse_date(f['inicio'] or ''), parse_date(f['fim'] or '')
        if ini:
            qs = qs.filter(data_saida__date__gte=ini)
        if fim:
            qs = qs.filter(data_saida__date__lte=fim)
    if f['q']:
        t = f['q'].strip()
        cond = Q(paciente__nome__icontains=t) | Q(paciente__cpf__icontains=t)
        if t.isdigit():
            cond |= Q(numero=int(t))
        qs = qs.filter(cond)
    if f['unidade'].isdigit():
        qs = qs.filter(leito__unidade_id=f['unidade'])
    if f['medico'].isdigit():
        qs = qs.filter(medico_id=f['medico'])
    if situacao == 'ativa':
        qs = qs.order_by('leito__unidade__ordem', 'leito__unidade__nome', 'leito__codigo')
    return render(request, 'internacao/internados.html', {
        'internacoes': qs[:300], 'f': f, 'situacao': situacao, 'pode_editar': _pode_editar(request),
        'unidades': Unidade.objects.filter(clinica=request.clinica),
        'medicos': Medico.objects.filter(clinica=request.clinica, ativo=True)})


@acesso('internacao', 'editar')
def internar(request):
    c = request.clinica
    if request.method == 'POST':
        form = InternacaoForm(request.POST, clinica=c)
        if form.is_valid():
            i = form.save(commit=False)
            i.clinica = c
            try:
                services.internar(i, form.cleaned_data['leito'], request.user)
            except ErroInternacao as e:
                form.add_error(None, str(e))
            else:
                messages.success(request, f'{i.paciente} internado(a) no leito {i.leito} (internação nº {i.numero}).')
                return redirect('internacao:detalhe', i.pk)
    else:
        inicial = {'data_admissao': timezone.localtime().replace(second=0, microsecond=0)}
        if request.GET.get('leito', '').isdigit():
            inicial['leito'] = request.GET['leito']
        pac = Paciente.objects.filter(clinica=c, pk=request.GET.get('paciente') or 0).first()
        if pac is None and inicial.get('leito'):
            lt = Leito.objects.filter(clinica=c, pk=inicial['leito'], status='reservado').first()
            pac = lt.reservado_para if lt else None
        if pac is not None:
            inicial.update({'paciente': pac.pk, 'operadora': pac.operadora_id, 'plano': pac.plano_id,
                            'carteirinha': pac.carteirinha})
        if request.GET.get('medico', '').isdigit():
            inicial['medico'] = request.GET['medico']
        form = InternacaoForm(initial=inicial, clinica=c)
    return render(request, 'internacao/internar.html', {'form': form})


def _internacao(request, pk):
    return get_object_or_404(Internacao.objects.select_related('paciente', 'medico', 'leito__unidade', 'operadora',
                                                               'plano', 'cid', 'cid_saida', 'criado_por'),
                             clinica=request.clinica, pk=pk)


@acesso('internacao')
def detalhe(request, pk):
    i = _internacao(request, pk)
    anteriores = (Internacao.objects.filter(clinica=request.clinica, paciente=i.paciente)
                  .exclude(pk=i.pk).select_related('leito__unidade')[:10])
    return render(request, 'internacao/detalhe.html', {
        'i': i, 'movs': i.movimentacoes.select_related('leito_origem__unidade', 'leito_destino__unidade', 'usuario'),
        'anteriores': anteriores, 'pode_editar': _pode_editar(request),
        'pode_prontuario': tem_permissao(request, 'prontuario'),
        'transf_form': TransferenciaForm(clinica=request.clinica, atual=i.leito),
        'prescricao': i.prescricoes.filter(status='ativa').prefetch_related('itens__medicamento').first(),
        'pendentes': i.doses.filter(status='pendente', horario__lt=timezone.now() - timedelta(minutes=30)).count()
        if i.ativa else 0,
        'prescritor': _prescritor(request), 'pode_conta': _pode_ver_conta(request),
        'alta_form': AltaForm(initial={'cid_saida': i.cid_id})})


@acesso('internacao', 'editar')
def editar(request, pk):
    i = _internacao(request, pk)
    form = InternacaoForm(request.POST or None, instance=i, clinica=request.clinica)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Dados da internação atualizados.')
        return redirect('internacao:detalhe', i.pk)
    return render(request, 'internacao/internar.html', {'form': form, 'i': i})


@require_POST
@acesso('internacao', 'editar')
def transferir(request, pk):
    i = _internacao(request, pk)
    form = TransferenciaForm(request.POST, clinica=request.clinica, atual=i.leito)
    if not form.is_valid():
        messages.error(request, 'Transferência não registrada: ' + ' '.join(
            str(e) for erros in form.errors.values() for e in erros))
        return redirect('internacao:detalhe', i.pk)
    d = form.cleaned_data
    try:
        services.transferir(i, d['leito'], request.user, d['motivo'], d['data'], d['higienizar'])
        messages.success(request, f'{i.paciente} transferido(a) para o leito {d["leito"]}.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect('internacao:detalhe', i.pk)


@require_POST
@acesso('internacao', 'editar')
def alta(request, pk):
    i = _internacao(request, pk)
    form = AltaForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Saída não registrada: ' + ' '.join(
            str(e) for erros in form.errors.values() for e in erros))
        return redirect('internacao:detalhe', i.pk)
    d = form.cleaned_data
    try:
        services.dar_alta(i, d['tipo_saida'], request.user, d['data'], d['resumo'], d['cid_saida'], d['destino'],
                          d['higienizar'])
        messages.success(request, f'Saída registrada: {i.get_tipo_saida_display().lower()}.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect('internacao:detalhe', i.pk)


@acesso('internacao')
def imprimir(request, pk):
    i = _internacao(request, pk)
    return render(request, 'internacao/imprimir.html', {
        'i': i, 'movs': i.movimentacoes.select_related('leito_origem__unidade', 'leito_destino__unidade')})


@require_POST
@acesso('internacao', 'editar')
def leito_situacao(request, pk):
    lt = get_object_or_404(Leito, clinica=request.clinica, pk=pk)
    acao = request.POST.get('acao')
    try:
        if acao == 'liberar':
            services.liberar(lt)
            messages.success(request, f'Leito {lt} liberado.')
        elif acao == 'bloquear':
            form = BloqueioForm(request.POST)
            if not form.is_valid():
                raise ErroInternacao('Informe a situação e o motivo.')
            services.bloquear(lt, form.cleaned_data['status'], form.cleaned_data['motivo'])
            messages.success(request, f'Leito {lt} indisponível.')
        elif acao == 'reservar':
            pac = Paciente.objects.filter(clinica=request.clinica, pk=request.POST.get('paciente') or 0).first()
            if pac is None:
                raise ErroInternacao('Escolha o paciente da reserva.')
            services.reservar(lt, pac, request.POST.get('motivo', ''))
            messages.success(request, f'Leito {lt} reservado para {pac}.')
        else:
            raise ErroInternacao('Ação inválida.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    voltar = request.POST.get('voltar', '')
    if not voltar.startswith('/') or voltar.startswith('//'):
        voltar = reverse('internacao:mapa')
    return redirect(f'{voltar}#u{lt.unidade_id}')


@acesso('internacao')
def indicadores(request):
    hoje = timezone.localdate()
    ini = parse_date(request.GET.get('inicio', '') or '') or hoje.replace(day=1)
    fim = parse_date(request.GET.get('fim', '') or '') or hoje
    if fim < ini:
        ini, fim = fim, ini
    if (fim - ini).days > 366:
        ini = fim - timedelta(days=366)
        messages.info(request, 'Período limitado a 1 ano.')
    return render(request, 'internacao/indicadores.html', {
        'ind': services.indicadores(request.clinica, ini, fim), 'ini': ini, 'fim': fim})


# ------------------------------------------------------------------ cadastros
class UnidadeCrud(Crud):
    model, form_class = Unidade, UnidadeForm
    modulo = 'internacao'
    nome, nome_plural, url, icone = 'Unidade de internação', 'Unidades de internação', 'internacao:unidade', \
        'bi-building'
    descricao = 'Setores com leitos (enfermarias, apartamentos, UTI...). Ao cadastrar, já é possível criar os leitos.'
    colunas = [('nome', 'Nome'), ('tipo', 'Tipo'), ('localizacao', 'Localização'), ('ordem', 'Ordem'),
               ('ativo', 'Ativa')]
    busca = ['nome', 'localizacao']


class LeitoCrud(Crud):
    model, form_class = Leito, LeitoForm
    modulo = 'internacao'
    nome, nome_plural, url, icone = 'Leito', 'Leitos', 'internacao:leito', 'bi-hospital'
    descricao = 'A situação (livre, ocupado, higienização...) é alterada pelo mapa de leitos.'
    colunas = [('unidade', 'Unidade'), ('codigo', 'Leito'), ('acomodacao', 'Acomodação'), ('sexo', 'Sexo'),
               ('status', 'Situação'), ('ativo', 'Ativo')]
    busca = ['codigo', 'unidade__nome']
    ordenacao = ['unidade__ordem', 'unidade__nome', 'codigo']

    @classmethod
    def base_queryset(cls, request):
        return super().base_queryset(request).select_related('unidade')



# ====================================================================== prescrição e checagem
def _prescritor(request):
    """Médico vinculado ao usuário, com permissão de editar a internação (quem pode prescrever)."""
    from contas.permissoes import medico_do_usuario
    return medico_do_usuario(request) if _pode_editar(request) else None


def _hora(txt, base=None):
    """'HH:MM' (hoje) ou 'AAAA-MM-DDTHH:MM' -> datetime com fuso; vazio -> None."""
    txt = (txt or '').strip()
    if not txt:
        return None
    try:
        if 'T' in txt or '-' in txt:
            dt = datetime.strptime(txt.replace('T', ' ')[:16], '%Y-%m-%d %H:%M')
        else:
            h = datetime.strptime(txt, '%H:%M').time()
            dt = datetime.combine(base or timezone.localdate(), h)
    except ValueError:
        raise ErroInternacao(f'Data/hora inválida: {txt}')
    return timezone.make_aware(dt)


def _linhas_post(request):
    """Linhas do formulário -> (itens para o serviço, linhas para redesenhar o formulário, erro)."""
    from cadastros.models import Medicamento
    P = request.POST
    campos = ('tipo', 'med_id', 'med_txt', 'dose', 'via', 'frequencia', 'primeiro_horario', 'horarios', 'observacao')
    listas = {c: P.getlist(c) for c in campos}
    linhas, itens, erro = [], [], ''
    for n in range(len(listas['med_txt'])):
        v = {c: (listas[c][n] if n < len(listas[c]) else '').strip() for c in campos}
        linhas.append({**v, 'texto': v['med_txt']})
        med = None
        if v['med_id'].isdigit():
            med = Medicamento.objects.filter(clinica=request.clinica, pk=v['med_id']).first()
        ph = None
        if v['primeiro_horario']:
            try:
                ph = datetime.strptime(v['primeiro_horario'], '%H:%M').time()
            except ValueError:
                erro = erro or f'1º horário inválido: {v["primeiro_horario"]}'
        itens.append({'tipo': v['tipo'], 'medicamento': med, 'descricao': '' if med else v['med_txt'],
                      'dose': v['dose'], 'via': v['via'], 'frequencia': v['frequencia'], 'primeiro_horario': ph,
                      'horarios': v['horarios'], 'observacao': v['observacao']})
    return itens, linhas, erro


@acesso('internacao', 'editar')
def prescrever(request, pk):
    from . import prescricao as rx
    from .models import ItemPrescrito
    i = _internacao(request, pk)
    medico = _prescritor(request)
    if medico is None:
        messages.error(request, 'Só médicos (usuário vinculado ao cadastro do médico) podem prescrever.')
        return redirect('internacao:detalhe', i.pk)
    if not i.ativa:
        messages.error(request, 'A internação está encerrada.')
        return redirect('internacao:detalhe', i.pk)
    atual = rx.vigente(i)
    ctx = {'i': i, 'atual': atual, 'medico': medico, 'tipos': ItemPrescrito.TIPOS, 'vias': ItemPrescrito.VIAS,
           'frequencias': ItemPrescrito.FREQUENCIAS}
    if request.method == 'POST':
        P = request.POST
        itens, linhas, erro = _linhas_post(request)
        try:
            if erro:
                raise ErroInternacao(erro)
            horas = int(P.get('horas') or 24)
            p = rx.prescrever(i, medico, request.user, itens, P.get('observacoes', ''), _hora(P.get('inicio')), horas)
        except (ErroInternacao, ValueError) as e:
            messages.error(request, str(e) if isinstance(e, ErroInternacao) else 'Validade inválida.')
            ctx.update({'linhas': linhas or [{}], 'post': P, 'observacoes_iniciais': P.get('observacoes', '')})
            return render(request, 'internacao/prescrever.html', ctx)
        alergias, interacoes = rx.avisos_seguranca(i.paciente, p.itens.select_related('medicamento'))
        for m in alergias:
            messages.error(request, m)
        for m in interacoes:
            messages.warning(request, m)
        messages.success(request, f'Prescrição emitida: {p.itens.count()} item(ns), válida até '
                                  f'{timezone.localtime(p.fim):%d/%m %H:%M}.')
        return redirect('internacao:checagem', i.pk)
    linhas = [] if request.GET.get('vazia') else rx.itens_para_renovar(atual)
    ctx.update({'linhas': linhas or [{}], 'renovando': bool(linhas),
                'observacoes_iniciais': atual.observacoes if atual and linhas else ''})
    return render(request, 'internacao/prescrever.html', ctx)


def _dia(request):
    return parse_date(request.GET.get('dia', '') or '') or timezone.localdate()


@acesso('internacao')
def checagem(request, pk):
    """Folha de checagem (aprazamento) do paciente no dia."""
    from .models import Dose, ItemPrescrito
    i = _internacao(request, pk)
    dia = _dia(request)
    ini = timezone.make_aware(datetime.combine(dia, datetime.min.time()))
    fim = ini + timedelta(days=1)
    doses = (Dose.objects.filter(internacao=i, horario__gte=ini, horario__lt=fim)
             .select_related('usuario', 'item__medicamento').order_by('horario'))
    por_item = {}
    for d in doses:
        por_item.setdefault(d.item_id, []).append(d)
    # itens com horários no dia + itens SN/contínuos de prescrições que valeram no dia
    itens = (ItemPrescrito.objects.filter(prescricao__internacao=i)
             .filter(Q(pk__in=por_item.keys()) |
                     (Q(frequencia__in=('sn', 'continuo'), prescricao__inicio__lt=fim, prescricao__fim__gt=ini) &
                      ~Q(prescricao__encerrada_em__lte=ini)))
             .select_related('prescricao__medico', 'medicamento', 'suspenso_por')
             .order_by('prescricao__inicio', 'ordem', 'id'))
    from farmacia.internacao import _dispensado_por_item
    dispensado = _dispensado_por_item(list(itens))
    linhas = [{'item': it, 'doses': por_item.get(it.pk, []), 'dispensado': dispensado.get(it.pk)} for it in itens]
    agora = timezone.now()
    from . import prescricao as rx
    return render(request, 'internacao/checagem.html', {
        'i': i, 'dia': dia, 'linhas': linhas, 'anterior': dia - timedelta(days=1), 'seguinte': dia + timedelta(days=1),
        'hoje': timezone.localdate(), 'atual': rx.vigente(i), 'pode_editar': _pode_editar(request),
        'prescritor': _prescritor(request), 'motivos': Dose.MOTIVOS, 'agora': agora,
        'limite_checar': agora + rx.JANELA_ANTECIPACAO})


@acesso('internacao')
def painel_medicacao(request):
    """Horários pendentes do hospital: atrasados e das próximas horas, por leito."""
    from .models import Dose
    horas = request.GET.get('horas', '2')
    horas = int(horas) if horas.isdigit() and 1 <= int(horas) <= 24 else 2
    unidade = request.GET.get('unidade', '')
    agora = timezone.now()
    qs = (Dose.objects.filter(clinica=request.clinica, status='pendente', internacao__status='ativa',
                              horario__lte=agora + timedelta(hours=horas),
                              horario__gte=agora - timedelta(hours=24))
          .select_related('item__medicamento', 'internacao__paciente', 'internacao__leito__unidade')
          .order_by('internacao__leito__unidade__ordem', 'internacao__leito__unidade__nome',
                    'internacao__leito__codigo', 'horario'))
    if unidade.isdigit():
        qs = qs.filter(internacao__leito__unidade_id=unidade)
    grupos = {}
    for d in qs:
        grupos.setdefault(d.internacao_id, {'i': d.internacao, 'doses': []})['doses'].append(d)
    from . import prescricao as rx
    return render(request, 'internacao/painel_medicacao.html', {
        'grupos': list(grupos.values()), 'horas': horas, 'unidade': unidade, 'total': qs.count(),
        'atrasadas': sum(1 for g in grupos.values() for d in g['doses'] if d.atrasada),
        'unidades': Unidade.objects.filter(clinica=request.clinica, ativo=True),
        'pode_editar': _pode_editar(request), 'motivos': Dose.MOTIVOS,
        'limite_checar': agora + rx.JANELA_ANTECIPACAO})


def _voltar(request, padrao):
    v = request.POST.get('voltar', '')
    return v if v.startswith('/') and not v.startswith('//') else padrao


@require_POST
@acesso('internacao', 'editar')
def dose_checar(request, pk):
    from . import prescricao as rx
    from .models import Dose
    d = get_object_or_404(Dose.objects.select_related('item'), clinica=request.clinica, pk=pk)
    acao = request.POST.get('acao')
    try:
        if acao == 'desfazer':
            rx.desfazer(d, request.user)
            messages.success(request, f'Checagem desfeita: {d.item.nome}.')
        else:
            quando = _hora(request.POST.get('hora'), timezone.localdate())
            if quando and quando > timezone.now() + timedelta(minutes=5):
                quando -= timedelta(days=1)  # hora digitada após a meia-noite referente a ontem
            rx.checar(d, request.user, acao, request.POST.get('motivo', ''), request.POST.get('observacao', ''),
                      quando)
            messages.success(request, f'{d.item.nome} {timezone.localtime(d.horario):%H:%M}: '
                                      f'{"administrado" if acao == "administrado" else "não administrado"}.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect(_voltar(request, reverse('internacao:checagem', args=[d.internacao_id])))


@require_POST
@acesso('internacao', 'editar')
def item_sn(request, pk):
    from . import prescricao as rx
    from .models import ItemPrescrito
    it = get_object_or_404(ItemPrescrito.objects.select_related('prescricao__internacao'),
                           prescricao__clinica=request.clinica, pk=pk)
    try:
        rx.registrar_sn(it, request.user, request.POST.get('observacao', ''))
        messages.success(request, f'Dose SN registrada: {it.nome}.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect(_voltar(request, reverse('internacao:checagem', args=[it.prescricao.internacao_id])))


@require_POST
@acesso('internacao', 'editar')
def item_suspender(request, pk):
    from . import prescricao as rx
    from .models import ItemPrescrito
    it = get_object_or_404(ItemPrescrito.objects.select_related('prescricao'), prescricao__clinica=request.clinica,
                           pk=pk)
    if _prescritor(request) is None:
        messages.error(request, 'Só médicos podem suspender itens da prescrição.')
    else:
        try:
            rx.suspender_item(it, request.user, request.POST.get('motivo', ''))
            messages.success(request, f'Item suspenso: {it.nome}.')
        except ErroInternacao as e:
            messages.error(request, str(e))
    return redirect(_voltar(request, reverse('internacao:checagem', args=[it.prescricao.internacao_id])))


@acesso('internacao')
def prescricao_imprimir(request, pk):
    from .models import Prescricao
    p = get_object_or_404(Prescricao.objects.select_related('internacao__paciente', 'internacao__leito__unidade',
                                                            'medico'), clinica=request.clinica, pk=pk)
    itens = p.itens.select_related('medicamento').prefetch_related('doses')
    return render(request, 'internacao/prescricao_imprimir.html', {'p': p, 'i': p.internacao, 'itens': itens})


# ====================================================================== conta hospitalar
def _pode_ver_conta(request):
    return tem_permissao(request, 'convenios') or tem_permissao(request, 'internacao')


def _pode_faturar(request):
    return tem_permissao(request, 'convenios', 'editar')


def _exigir(request, editar=False):
    if not request.user.is_authenticated:
        return redirect('contas:login')
    if getattr(request, 'clinica', None) is None:
        return redirect('contas:selecionar_clinica')
    if not (_pode_faturar(request) if editar else _pode_ver_conta(request)):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    return None


def _dec(txt):
    from cadastros.importacao import decimal_br
    return decimal_br(txt)


def conta(request, pk):
    from . import conta as cs
    from .models import GRUPOS_CONTA
    resp = _exigir(request)
    if resp:
        return resp
    i = _internacao(request, pk)
    c = cs.obter(i)
    if c.status == 'aberta' and _pode_faturar(request):
        cs.atualizar(c, request.user)
        c.refresh_from_db()
    itens = c.itens.select_related('medico', 'item_dispensacao__dispensacao', 'usuario')
    erros, avisos = cs.pendencias(c)
    from .models import PrecoHospitalar
    return render(request, 'internacao/conta.html', {
        'i': i, 'c': c, 'itens': itens, 'totais': c.totais(), 'erros': erros, 'avisos': avisos,
        'pode_faturar': _pode_faturar(request), 'grupos': GRUPOS_CONTA,
        'precos': PrecoHospitalar.objects.filter(clinica=request.clinica, ativo=True).exclude(grupo='diaria')
        .filter(Q(operadora__isnull=True) | Q(operadora=c.operadora_id)).order_by('grupo', 'descricao'),
        'medicos': Medico.objects.filter(clinica=request.clinica, ativo=True),
        'guia': getattr(c, 'guia', None)})


@require_POST
def conta_acao(request, pk):
    from . import conta as cs
    resp = _exigir(request, editar=True)
    if resp:
        return resp
    i = _internacao(request, pk)
    c = cs.obter(i)
    acao = request.POST.get('acao')
    try:
        if acao == 'atualizar':
            cs.atualizar(c, request.user)
            messages.success(request, 'Conta atualizada (diárias e farmácia).')
        elif acao == 'fechar':
            cs.fechar(c, request.user)
            messages.success(request, 'Conta fechada e conferida.')
        elif acao == 'reabrir':
            cs.reabrir(c)
            messages.success(request, 'Conta reaberta.')
        elif acao == 'faturar':
            cs.faturar(c, request.user)
            c.refresh_from_db()
            if c.operadora_id:
                messages.success(request, f'Guia TISS de resumo de internação nº {c.guia.numero_guia} gerada: '
                                          'ela entra no próximo lote do convênio (Convênios e TISS › Lotes).')
            else:
                messages.success(request, 'Conta a receber gerada no financeiro.')
        elif acao == 'estornar':
            cs.estornar_faturamento(c)
            messages.success(request, 'Faturamento desfeito: a conta voltou para "fechada".')
        else:
            raise ErroInternacao('Ação inválida.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect('internacao:conta', i.pk)


@require_POST
def conta_lancar(request, pk):
    from . import conta as cs
    from .models import PrecoHospitalar
    resp = _exigir(request, editar=True)
    if resp:
        return resp
    i = _internacao(request, pk)
    c = cs.obter(i)
    P = request.POST
    try:
        p = PrecoHospitalar.objects.filter(clinica=request.clinica, pk=P.get('preco') or 0).first()
        medico = Medico.objects.filter(clinica=request.clinica, pk=P.get('medico') or 0).first()
        data = parse_date(P.get('data', '') or '')
        qtd = _dec(P.get('quantidade')) or Decimal('1')
        if p:
            valor = _dec(P.get('valor_unitario'))
            cs.lancar(c, request.user, p.grupo, p.descricao, qtd, p.valor if valor is None else valor, data,
                      p.codigo, p.tabela_tiss, medico)
        else:
            cs.lancar(c, request.user, P.get('grupo', ''), P.get('descricao', ''), qtd,
                      _dec(P.get('valor_unitario')), data, P.get('codigo', ''), P.get('tabela', ''), medico)
        messages.success(request, 'Item lançado na conta.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect('internacao:conta', i.pk)


@require_POST
def conta_item(request, pk, item_pk):
    from . import conta as cs
    from .models import ItemConta
    resp = _exigir(request, editar=True)
    if resp:
        return resp
    i = _internacao(request, pk)
    it = get_object_or_404(ItemConta, conta__internacao=i, pk=item_pk)
    try:
        if request.POST.get('acao') == 'remover':
            cs.remover(it)
            messages.success(request, 'Item removido.')
        else:
            qtd = _dec(request.POST.get('quantidade')) if 'quantidade' in request.POST else None
            cs.ajustar(it, qtd, _dec(request.POST.get('valor_unitario')))
            messages.success(request, 'Item ajustado.')
    except ErroInternacao as e:
        messages.error(request, str(e))
    return redirect('internacao:conta', i.pk)


def conta_imprimir(request, pk):
    from . import conta as cs
    resp = _exigir(request)
    if resp:
        return resp
    i = _internacao(request, pk)
    c = cs.obter(i)
    return render(request, 'internacao/conta_imprimir.html', {
        'i': i, 'c': c, 'itens': c.itens.select_related('medico'), 'totais': c.totais(),
        'guia': getattr(c, 'guia', None)})


def contas(request):
    from .models import ContaHospitalar
    resp = _exigir(request)
    if resp:
        return resp
    status = request.GET.get('status', '')
    qs = (ContaHospitalar.objects.filter(clinica=request.clinica)
          .select_related('internacao__paciente', 'internacao__leito__unidade', 'operadora'))
    if status in dict(ContaHospitalar.STATUS):
        qs = qs.filter(status=status)
    # internações encerradas ainda sem conta
    sem_conta = (Internacao.objects.filter(clinica=request.clinica, status='encerrada', conta__isnull=True)
                 .select_related('paciente', 'operadora')[:50])
    return render(request, 'internacao/contas.html', {
        'contas': qs[:300], 'status': status, 'opcoes': ContaHospitalar.STATUS, 'sem_conta': sem_conta,
        'total': sum((x.valor_total for x in qs[:300]), Decimal('0'))})


@acesso('internacao')
def solicitacao_imprimir(request, pk):
    i = _internacao(request, pk)
    return render(request, 'internacao/solicitacao_imprimir.html', {'i': i, 'c': request.clinica})


class PrecoHospitalarCrud(Crud):
    from .forms import PrecoHospitalarForm as _F
    from .models import PrecoHospitalar as _M
    model, form_class = _M, _F
    modulo = 'convenios'
    nome, nome_plural, url, icone = 'Preço hospitalar', 'Tabela de preços hospitalar', 'internacao:preco', \
        'bi-tags'
    descricao = ('Diárias por acomodação, taxas, procedimentos, gases e preços de medicamentos/materiais na conta. '
                 'Preço com convênio vale só para ele; sem convênio é o padrão (particular e demais convênios).')
    colunas = [('grupo', 'Grupo'), ('descricao', 'Descrição'), ('acomodacao', 'Acomodação'), ('produto', 'Produto'),
               ('codigo', 'Código'), ('tabela_tiss', 'Tabela'), ('operadora', 'Convênio'), ('valor', 'Valor', 'moeda'),
               ('ativo', 'Ativo')]
    busca = ['descricao', 'codigo', 'produto__nome']
    from .models import GRUPOS_CONTA as _G
    filtros = [('grupo', 'Grupo', list(_G))]
