import json
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from contas.crud import Crud
from contas.permissoes import acesso, tem_permissao

from . import services
from .forms import ProfissionalForm, SetorForm, TurnoForm
from .models import FAIXAS, Alocacao, Escala, Profissional, Setor, Troca, Turno
from .services import ErroEscala

LETRA_SEMANA = ['S', 'T', 'Q', 'Q', 'S', 'S', 'D']


def _pode_editar(request):
    return tem_permissao(request, 'escala', 'editar')


def _escala(request, pk):
    escala = get_object_or_404(Escala.objects.select_related('setor'), pk=pk, clinica=request.clinica)
    if not escala.publicada and not _pode_editar(request):
        raise Http404  # rascunho só para quem monta a escala
    return escala


def _dias(escala):
    hoje = timezone.localdate()
    return [{'d': d, 'letra': LETRA_SEMANA[d.weekday()], 'fds': d.weekday() >= 5, 'hoje': d == hoje}
            for d in escala.dias]


# ------------------------------------------------------------------ escalas do mês
@acesso('escala')
def escalas(request):
    comp = services.competencia_de(request.GET.get('mes') or request.POST.get('mes'))
    pode = _pode_editar(request)
    if request.method == 'POST':
        if not pode:
            raise PermissionDenied
        setor = get_object_or_404(Setor, pk=request.POST.get('setor'), clinica=request.clinica)
        escala = services.obter_escala(setor, comp, request.user)
        if request.POST.get('continuar') and not escala.alocacoes.exists():
            try:
                n = services.continuar_mes_anterior(escala, request.user)
                messages.success(request, f'Escala criada com o ciclo do mês anterior ({n} lançamentos).')
            except ErroEscala as e:
                messages.warning(request, f'Escala criada em branco: {e}')
        return redirect('escala:grade', escala.pk)
    services.garantir_turnos(request.clinica)
    existentes = {e.setor_id: e for e in Escala.objects.filter(clinica=request.clinica, competencia=comp)}
    linhas = []
    for s in Setor.objects.filter(clinica=request.clinica, ativo=True):
        e = existentes.get(s.pk)
        if e and not e.publicada and not pode:
            e = None
        linhas.append({'s': s, 'e': e, 'n': e.alocacoes.values('profissional').distinct().count() if e else 0})
    return render(request, 'escala/escalas.html', {
        'comp': comp, 'anterior': services.mes_seguinte(comp, -1), 'proximo': services.mes_seguinte(comp),
        'linhas': linhas, 'pode_editar': pode, 'aba': 'escalas',
        'sem_profissionais': not Profissional.objects.filter(clinica=request.clinica, ativo=True).exists()})


# ------------------------------------------------------------------ grade
def _celulas_post(request):
    try:
        bruto = json.loads(request.POST.get('grade') or '{}')
        return {(int(pid), int(dia)): str(cod or '')[:4] for pid, dias in bruto.items() for dia, cod in dias.items()}
    except (ValueError, AttributeError, TypeError):
        raise ErroEscala('Grade inválida: recarregue a página.')


@acesso('escala')
def grade(request, pk):
    escala = _escala(request, pk)
    pode = _pode_editar(request)
    if request.method == 'POST':
        if not pode:
            raise PermissionDenied
        acao = request.POST.get('acao', 'salvar')
        try:
            if acao == 'salvar':
                n = services.salvar_grade(escala, _celulas_post(request), request.user,
                                          request.POST.get('motivo', ''))
                messages.success(request, f'Escala salva ({n} alteração(ões)).' if n else 'Nenhuma alteração.')
            elif acao == 'continuar':
                n = services.continuar_mes_anterior(escala, request.user)
                messages.success(request, f'{n} lançamento(s) copiados do ciclo do mês anterior.')
            elif acao == 'publicar':
                services.publicar(escala, request.user)
                messages.success(request, 'Escala publicada: a equipe já pode consultá-la.')
            elif acao == 'despublicar':
                services.despublicar(escala)
                messages.success(request, 'A escala voltou para rascunho.')
            elif acao == 'excluir':
                if escala.publicada:
                    raise ErroEscala('Volte a escala para rascunho antes de excluir.')
                escala.delete()
                messages.success(request, 'Escala excluída.')
                return redirect(f"{reverse('escala:escalas')}?mes={escala.competencia:%Y-%m}")
            elif acao == 'observacoes':
                escala.observacoes = request.POST.get('observacoes', '')[:2000]
                escala.save(update_fields=['observacoes', 'atualizado_em'])
                messages.success(request, 'Observações salvas.')
            else:
                raise ErroEscala('Ação inválida.')
        except ErroEscala as e:
            messages.error(request, str(e))
        return redirect('escala:grade', escala.pk)
    tps = services.turnos(request.clinica)
    lns = services.linhas(escala)
    dias = _dias(escala)
    for ln in lns:
        ln['cel'] = [{'a': ln['dias'].get(x['d'].day), 'x': x} for x in dias]
        ln['horas'] = sum(a.turno.horas for a in ln['dias'].values() if a.turno_id and not a.falta)
    cob = services.cobertura(escala)
    na_grade = {ln['p'].pk for ln in lns}
    return render(request, 'escala/grade.html', {
        'e': escala, 'linhas': lns, 'dias': dias, 'turnos': tps, 'ausencias': Alocacao.AUSENCIAS,
        'faixas': [(f, n, [{'c': cob[x['d'].day][f], 'm': escala.setor.minimo(f), 'x': x} for x in dias])
                   for f, n, *_ in FAIXAS],
        'alertas': services.alertas(escala), 'alteracoes': escala.alteracoes.select_related('profissional', 'usuario')[:50],
        'pode_editar': pode, 'aba': 'escalas',
        'disponiveis': Profissional.objects.filter(clinica=request.clinica, ativo=True).exclude(pk__in=na_grade),
        'dados_js': {
            'turnos': {t.sigla: {'h': float(t.horas), 'f': t.faixas(), 'cor': t.cor} for t in tps},
            'minimos': {f: escala.setor.minimo(f) for f, *_ in FAIXAS},
            'ndias': len(escala.dias), 'fds': [d.weekday() >= 5 for d in escala.dias],
            'carga': {ln['p'].pk: ln['p'].carga_mensal for ln in lns},
            'nivel': {ln['p'].pk: ln['p'].nivel for ln in lns},
            'disp': {p.pk: {'nome': p.nome, 'cat': p.sigla_categoria, 'carga': p.carga_mensal, 'nivel': p.nivel}
                     for p in Profissional.objects.filter(clinica=request.clinica, ativo=True).exclude(pk__in=na_grade)},
        }})


@acesso('escala')
def imprimir(request, pk):
    escala = _escala(request, pk)
    lns = services.linhas(escala, incluir_lotados=False)
    for ln in lns:
        ln['horas'] = sum(a.turno.horas for a in ln['dias'].values() if a.turno_id and not a.falta)
        ln['celulas'] = [ln['dias'].get(d.day) for d in escala.dias]
    cob = services.cobertura(escala)
    return render(request, 'escala/imprimir.html', {
        'e': escala, 'linhas': lns, 'dias': _dias(escala), 'turnos': services.turnos(request.clinica),
        'ausencias': Alocacao.AUSENCIAS,
        'faixas': [(n, [cob[d.day][f] for d in escala.dias]) for f, n, *_ in FAIXAS]})


# ------------------------------------------------------------------ plantão do dia
@acesso('escala')
def plantao(request):
    dia = parse_date(request.GET.get('dia') or '') or timezone.localdate()
    pode = _pode_editar(request)
    setores = services.plantao(request.clinica, dia)
    em_escala = {a.profissional_id for turnos_ in setores.values() for lista in turnos_.values() for a in lista}
    return render(request, 'escala/plantao.html', {
        'dia': dia, 'ontem': dia - timedelta(days=1), 'amanha': dia + timedelta(days=1), 'setores': setores,
        'pode_editar': pode, 'aba': 'plantao', 'hoje': timezone.localdate(),
        'substitutos': Profissional.objects.filter(clinica=request.clinica, ativo=True).exclude(pk__in=em_escala)})


@require_POST
@acesso('escala', 'editar')
def alocacao_acao(request, pk):
    a = get_object_or_404(Alocacao.objects.select_related('escala', 'turno', 'profissional'), pk=pk,
                          escala__clinica=request.clinica)
    acao = request.POST.get('acao')
    try:
        if acao == 'falta':
            services.marcar_falta(a, request.user, True, request.POST.get('motivo', ''))
            messages.success(request, f'Falta de {a.profissional} registrada.')
        elif acao == 'desfazer_falta':
            services.marcar_falta(a, request.user, False)
            messages.success(request, f'Falta de {a.profissional} desfeita.')
        elif acao == 'cobrir':
            sub = get_object_or_404(Profissional, pk=request.POST.get('substituto') or 0, clinica=request.clinica)
            services.cobrir(a, sub, request.user)
            messages.success(request, f'{sub} escalado(a) para cobrir {a.profissional}.')
        else:
            raise ErroEscala('Ação inválida.')
    except ErroEscala as e:
        messages.error(request, str(e))
    voltar = request.POST.get('voltar', '')
    if voltar.startswith('/') and not voltar.startswith('//'):
        return redirect(voltar)
    return redirect(f"{reverse('escala:plantao')}?dia={a.data:%Y-%m-%d}")


# ------------------------------------------------------------------ minha escala e horas
def _em_troca(ids):
    """Alocações que já estão num pedido de troca em andamento."""
    abertas = Troca.objects.filter(status__in=Troca.ABERTAS).filter(Q(alocacao__in=ids) | Q(alocacao_colega__in=ids))
    return {pk for par in abertas.values_list('alocacao', 'alocacao_colega') for pk in par if pk}


def _trocavel(a, agora, em_troca):
    return bool(a.turno_id) and not a.falta and a.periodo()[0] > agora and a.pk not in em_troca


@acesso(None)
def minha(request):
    hoje = timezone.localdate()
    services.expirar_trocas(request.clinica)
    prof, alocs = services.minha_escala(request.user, request.clinica, hoje - timedelta(days=hoje.weekday()))
    horas = {}
    agora = timezone.now()
    em_troca = _em_troca([a.pk for a in alocs])
    for a in alocs:
        a.trocavel = _trocavel(a, agora, em_troca)
        a.em_troca = a.pk in em_troca
        if a.turno_id and not a.falta:
            chave = a.data.replace(day=1)
            horas[chave] = horas.get(chave, 0) + a.turno.horas
    trocas = []
    if prof:
        trocas = (Troca.objects.filter(Q(solicitante=prof) | Q(colega=prof))
                  .select_related('solicitante', 'colega', 'turno', 'turno_colega', 'escala__setor',
                                  'escala_colega__setor')[:20])
    return render(request, 'escala/minha.html', {'prof': prof, 'alocs': alocs, 'hoje': hoje, 'trocas': trocas,
                                                 'horas': sorted(horas.items()), 'aba': 'minha'})


def _meu_profissional(request):
    prof = Profissional.objects.filter(clinica=request.clinica, usuario=request.user, ativo=True).first()
    if prof is None:
        raise PermissionDenied
    return prof


@acesso(None)
def trocar(request, pk):
    prof = _meu_profissional(request)
    a = get_object_or_404(Alocacao.objects.select_related('turno', 'escala__setor'), pk=pk, profissional=prof,
                          escala__status='publicada')
    colegas = (Profissional.objects.filter(clinica=request.clinica, ativo=True, usuario__isnull=False)
               .exclude(pk=prof.pk))
    colegas = [c for c in colegas if (c.nivel or c.categoria) == (prof.nivel or prof.categoria)]
    colega = next((c for c in colegas if str(c.pk) == (request.POST.get('colega') or request.GET.get('colega'))), None)
    if request.method == 'POST':
        try:
            if colega is None:
                raise ErroEscala('Escolha o colega.')
            contra = None
            if request.POST.get('contrapartida'):
                contra = get_object_or_404(Alocacao.objects.select_related('turno', 'escala'),
                                           pk=request.POST['contrapartida'], profissional=colega)
            services.pedir_troca(a, colega, contra, request.POST.get('motivo', ''), request.user)
            messages.success(request, f'Pedido enviado a {colega}. Depois do aceite, a coordenação aprova.')
            return redirect('escala:minha')
        except ErroEscala as e:
            messages.error(request, str(e))
    plantoes_colega = []
    if colega:
        agora, hoje = timezone.now(), timezone.localdate()
        plantoes_colega = list(Alocacao.objects.filter(
            profissional=colega, escala__status='publicada', turno__isnull=False, falta=False,
            data__range=(hoje, hoje + timedelta(days=60))).select_related('turno', 'escala__setor')
            .order_by('data', 'turno__inicio'))
        em_troca = _em_troca([x.pk for x in plantoes_colega])
        plantoes_colega = [x for x in plantoes_colega if _trocavel(x, agora, em_troca)]
    return render(request, 'escala/trocar.html', {'a': a, 'prof': prof, 'colegas': colegas, 'colega': colega,
                                                  'plantoes_colega': plantoes_colega, 'aba': 'minha'})


@require_POST
@acesso(None)
def troca_acao(request, pk):
    t = get_object_or_404(Troca.objects.select_related('solicitante', 'colega', 'turno', 'turno_colega'), pk=pk,
                          clinica=request.clinica)
    acao = request.POST.get('acao')
    resposta = request.POST.get('resposta', '')
    try:
        if acao in ('aceitar', 'recusar'):
            services.responder_troca(t, request.user, acao == 'aceitar', resposta)
            messages.success(request, 'Troca aceita: agora falta a aprovação da coordenação.' if acao == 'aceitar'
                             else 'Troca recusada.')
        elif acao == 'cancelar':
            services.cancelar_troca(t, request.user)
            messages.success(request, 'Pedido de troca cancelado.')
        elif acao in ('aprovar', 'reprovar'):
            if not _pode_editar(request):
                raise PermissionDenied
            services.decidir_troca(t, request.user, acao == 'aprovar', resposta)
            messages.success(request, 'Troca aprovada e escala atualizada.' if acao == 'aprovar'
                             else 'Troca recusada.')
        else:
            raise ErroEscala('Ação inválida.')
    except ErroEscala as e:
        messages.error(request, str(e))
    voltar = request.POST.get('voltar', '')
    if voltar.startswith('/') and not voltar.startswith('//'):
        return redirect(voltar)
    return redirect('escala:minha')


@acesso('escala')
def trocas(request):
    services.expirar_trocas(request.clinica)
    qs = (Troca.objects.filter(clinica=request.clinica)
          .select_related('solicitante', 'colega', 'turno', 'turno_colega', 'escala__setor', 'escala_colega__setor',
                          'decidida_por'))
    pendentes = list(qs.filter(status='coordenacao').order_by('data'))
    for t in pendentes:
        try:
            t.avisos, t.erro = services.validar_troca(t), ''
        except ErroEscala as e:
            t.avisos, t.erro = [], str(e)
    return render(request, 'escala/trocas.html', {
        'pendentes': pendentes, 'com_colega': qs.filter(status='colega').order_by('data'),
        'historico': qs.exclude(status__in=Troca.ABERTAS)[:50], 'pode_editar': _pode_editar(request),
        'aba': 'trocas'})


@acesso('escala')
def horas(request):
    comp = services.competencia_de(request.GET.get('mes'))
    linhas = services.horas_mes(request.clinica, comp, so_publicadas=not _pode_editar(request))
    return render(request, 'escala/horas.html', {
        'comp': comp, 'anterior': services.mes_seguinte(comp, -1), 'proximo': services.mes_seguinte(comp),
        'linhas': linhas, 'aba': 'horas',
        'total': sum(ln['horas'] for ln in linhas), 'noturnas': sum(ln['noturnas'] for ln in linhas)})


# ------------------------------------------------------------------ cadastros
class ProfissionalCrud(Crud):
    model, form_class = Profissional, ProfissionalForm
    modulo = 'escala'
    nome, nome_plural, url, icone = 'Profissional', 'Equipe de enfermagem', 'escala:profissional', 'bi-person-badge'
    descricao = 'Enfermeiros, técnicos e auxiliares que entram na escala. Ligue o usuário para ele ver a própria escala.'
    colunas = [('nome', 'Nome'), ('categoria', 'Categoria'), ('coren_completo', 'COREN'), ('setor', 'Lotação'),
               ('vinculo', 'Vínculo'), ('carga_mensal', 'Carga (h/mês)'), ('ativo', 'Ativo')]
    busca = ['nome', 'coren']
    filtros = [('categoria', 'Categoria', Profissional.CATEGORIAS)]


class TurnoCrud(Crud):
    model, form_class = Turno, TurnoForm
    modulo = 'escala'
    nome, nome_plural, url, icone = 'Turno', 'Turnos', 'escala:turno', 'bi-clock'
    descricao = ('Os turnos aparecem na grade pela sigla. FO, FE, LI e CU são reservados para folga, férias, '
                 'licença e curso.')
    colunas = [('sigla', 'Sigla'), ('nome', 'Nome'), ('inicio', 'Início'), ('fim', 'Término'), ('horas', 'Horas'),
               ('ativo', 'Ativo')]
    pode_excluir = True


class SetorCrud(Crud):
    model, form_class = Setor, SetorForm
    modulo = 'escala'
    nome, nome_plural, url, icone = 'Setor', 'Setores da escala', 'escala:setor', 'bi-diagram-3'
    descricao = 'Cada setor tem a sua escala mensal. A equipe mínima gera alerta quando a escala não a cobre.'
    colunas = [('nome', 'Nome'), ('unidade', 'Unidade de internação'), ('min_enf_dia', 'Enf. dia'),
               ('min_tec_dia', 'Téc. dia'), ('min_enf_noite', 'Enf. noite'), ('min_tec_noite', 'Téc. noite'),
               ('ativo', 'Ativo')]
    busca = ['nome']
