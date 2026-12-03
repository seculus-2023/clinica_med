"""Consultório médico: fila do dia, tela única de atendimento e emissão de documentos.

Acesso pelo perfil (módulo Consultório) e exclusivo de usuário vinculado a um médico ativo: Visualizar consulta,
Visualizar e editar atende e emite documentos. O médico só vê e altera os próprios atendimentos.
"""
from datetime import datetime, timedelta
from functools import wraps

from django.contrib import messages
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from agenda.models import Agendamento
from cadastros.models import Especialidade, Medicamento, Paciente
from contas.permissoes import medico_consultorio, tem_permissao
from documentos.models import Documento, ModeloDocumento
from prontuario.models import Atendimento, ExameLaboratorial, HistoricoClinico
from prontuario.views import AtendimentoForm, _alerta_retorno, _escolher_modelo, registrar

from . import services
from .services import ErroConsultorio


# ------------------------------------------------------------------ acesso
def somente_medico(view=None, acao='ver'):
    """Médico vinculado ao usuário e perfil com o módulo Consultório (acao='editar' para atender/emitir)."""
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('contas:login')
            if getattr(request, 'clinica', None) is None:
                return redirect('contas:selecionar_clinica')
            med = medico_consultorio(request)
            if med is None:
                return render(request, 'consultorio/sem_acesso.html', status=403)
            request.medico = med
            request.pode_atender = tem_permissao(request, 'consultorio', 'editar')
            if acao == 'editar' and not request.pode_atender:
                return render(request, 'consultorio/sem_acesso.html', {'somente_leitura': True}, status=403)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator(view) if view else decorator


def _atendimento(request, pk):
    return get_object_or_404(Atendimento.objects.select_related('paciente', 'medico', 'agendamento', 'cid_principal',
                                                                'modelo'),
                             pk=pk, clinica=request.clinica, medico=request.medico)


def _ajax(request):
    return request.headers.get('x-requested-with') == 'XMLHttpRequest'


# ------------------------------------------------------------------ fila do dia
@somente_medico
def fila(request):
    med = request.medico
    hoje = timezone.localdate()
    data = parse_date(request.GET.get('data', '')) or hoje
    tz = timezone.get_current_timezone()
    ini = timezone.make_aware(datetime.combine(data, datetime.min.time()), tz)
    ags = list(Agendamento.objects.filter(clinica=request.clinica, medico=med, inicio__gte=ini,
                                          inicio__lt=ini + timedelta(days=1))
               .exclude(status='cancelado').select_related('paciente', 'tipo', 'operadora').order_by('inicio'))
    atend = {a.agendamento_id: a for a in Atendimento.objects.filter(agendamento__in=ags)}
    for ag in ags:
        ag.atend = atend.get(ag.pk)
    avulsos = Atendimento.objects.filter(clinica=request.clinica, medico=med, agendamento__isnull=True,
                                         data__gte=ini, data__lt=ini + timedelta(days=1)).select_related('paciente')
    em_andamento = Atendimento.objects.filter(clinica=request.clinica, medico=med, status='aberto').exclude(
        data__gte=ini, data__lt=ini + timedelta(days=1)).select_related('paciente')[:10]
    cont = {s: sum(1 for a in ags if a.status == s) for s in ('aguardando', 'em_atendimento', 'concluido', 'faltou')}
    return render(request, 'consultorio/fila.html', {
        'medico': med, 'data': data, 'hoje': hoje, 'ags': ags, 'avulsos': avulsos, 'pendentes': em_andamento,
        'cont': cont, 'total': len(ags), 'anterior': data - timedelta(days=1), 'seguinte': data + timedelta(days=1)})


@somente_medico(acao='editar')
@require_POST
def iniciar(request, ag_pk):
    ag = get_object_or_404(Agendamento.objects.select_related('paciente'), pk=ag_pk, clinica=request.clinica,
                           medico=request.medico)
    try:
        a = services.iniciar(ag, request.medico, request.user)
    except ErroConsultorio as e:
        messages.error(request, str(e))
        return redirect('consultorio:fila')
    registrar(request, a.paciente, 'Consultório: atendimento aberto')
    return redirect('consultorio:atendimento', a.pk)


@somente_medico(acao='editar')
@require_POST
def avulso(request):
    p = Paciente.objects.filter(clinica=request.clinica, pk=request.POST.get('paciente') or 0).first()
    if p is None:
        messages.error(request, 'Escolha o paciente.')
        return redirect('consultorio:fila')
    a = services.iniciar_avulso(p, request.medico, request.user)
    registrar(request, p, 'Consultório: atendimento avulso aberto')
    return redirect('consultorio:atendimento', a.pk)


@somente_medico(acao='editar')
@require_POST
def chamar(request, ag_pk):
    from senhas.services import ErroSenha, chamar_agendamento
    ag = get_object_or_404(Agendamento, pk=ag_pk, clinica=request.clinica, medico=request.medico)
    try:
        senha = chamar_agendamento(ag, request.user)
        messages.success(request, f'{ag.paciente.nome} chamado(a) no painel (senha {senha.codigo}).')
    except ErroSenha as e:
        messages.error(request, str(e))
    return redirect('consultorio:fila')


@somente_medico
def historico(request):
    """Atendimentos do médico, com busca por paciente."""
    q = request.GET.get('q', '').strip()
    qs = Atendimento.objects.filter(clinica=request.clinica, medico=request.medico).select_related(
        'paciente', 'cid_principal').annotate(n_docs=Count('documentos')).order_by('-data')
    if q:
        qs = qs.filter(Q(paciente__nome__icontains=q) | Q(paciente__cpf__icontains=q))
    if request.GET.get('situacao') in ('aberto', 'finalizado'):
        qs = qs.filter(status=request.GET['situacao'])
    return render(request, 'consultorio/historico.html', {'atendimentos': qs[:200], 'q': q,
                                                          'situacao': request.GET.get('situacao', '')})


@require_POST
def trocar_menu(request):
    """Alterna entre o menu do médico e o menu completo da clínica."""
    if not request.user.is_authenticated:
        return redirect('contas:login')
    if request.POST.get('menu') == 'completo':
        request.session['menu_completo'] = True
        from contas.permissoes import tem_permissao
        if tem_permissao(request, 'dashboard'):
            return redirect('painel:dashboard')
        return redirect('consultorio:fila')
    request.session.pop('menu_completo', None)
    return redirect('consultorio:fila')


# ------------------------------------------------------------------ tela de atendimento
class ConsultaForm(AtendimentoForm):
    """Registro da consulta (SOAP + campos do modelo da especialidade); médico e data vêm do atendimento."""

    class Meta(AtendimentoForm.Meta):
        exclude = ['paciente', 'medico', 'data']


ABAS = ('anamnese', 'exame', 'conduta', 'registro', 'receita', 'atestado', 'exames', 'outros', 'documentos')


def _resumo(a):
    p = a.paciente
    anteriores = list(Atendimento.objects.filter(paciente=p).exclude(pk=a.pk).select_related(
        'medico', 'cid_principal')[:6])
    vital = next((x for x in Atendimento.objects.filter(paciente=p).exclude(pk=a.pk)[:20] if x.tem_sinais_vitais),
                 None)
    receitas = (Documento.objects.filter(paciente=p, tipo__in=('receita', 'receita_especial'))
                .exclude(atendimento=a).select_related('medico').prefetch_related('itens__medicamento')[:5])
    return {'hist': HistoricoClinico.objects.filter(paciente=p).first(), 'anteriores': anteriores,
            'ultimo_vital': vital, 'receitas_anteriores': receitas}


def _linhas_receita(request, a):
    """Linhas iniciais da receita: em branco ou repetindo uma receita anterior do paciente (?repetir=<id>)."""
    linhas = []
    rid = request.GET.get('repetir', '')
    if rid.isdigit():
        doc = Documento.objects.filter(pk=rid, paciente=a.paciente, clinica=request.clinica,
                                       tipo__in=('receita', 'receita_especial')).first()
        if doc:
            for i in doc.itens.select_related('medicamento'):
                linhas.append({'id': i.medicamento_id or '', 'texto': i.nome, 'quantidade': i.quantidade,
                               'posologia': i.posologia})
    while len(linhas) < 3:
        linhas.append({'id': '', 'texto': '', 'quantidade': '', 'posologia': ''})
    return linhas


@somente_medico
def atendimento(request, pk):
    a = _atendimento(request, pk)
    modelo = _escolher_modelo(request, request.medico, a)
    form = ConsultaForm(request.POST or None, instance=a, clinica=request.clinica, modelo=modelo)
    if request.method == 'POST':
        if not request.pode_atender:
            return render(request, 'consultorio/sem_acesso.html', {'somente_leitura': True}, status=403)
        if a.finalizado:
            if _ajax(request):
                return JsonResponse({'ok': False, 'erro': 'Atendimento finalizado.'}, status=409)
            messages.warning(request, 'Atendimento já finalizado: use um adendo no prontuário.')
            return redirect('consultorio:atendimento', a.pk)
        if form.is_valid():
            form.save()
            _alerta_retorno(a)
            if request.POST.get('finalizar'):
                services.finalizar(a)
                registrar(request, a.paciente, 'Consultório: atendimento finalizado/assinado')
                messages.success(request, 'Atendimento finalizado e assinado.')
                return redirect('consultorio:atendimento', a.pk)
            registrar(request, a.paciente, 'Consultório: atendimento salvo')
            if _ajax(request):
                return JsonResponse({'ok': True, 'hora': f'{timezone.localtime():%H:%M}'})
            messages.success(request, 'Atendimento salvo.')
            return redirect(f"{reverse('consultorio:atendimento', args=[a.pk])}?aba={request.POST.get('aba', '')}")
        if _ajax(request):
            erros = {f: [str(e) for e in errs] for f, errs in form.errors.items()}
            return JsonResponse({'ok': False, 'erros': erros}, status=400)
        messages.error(request, 'Confira os campos destacados.')
    else:
        registrar(request, a.paciente, 'Consultório: atendimento aberto')

    aba = request.GET.get('aba') if request.GET.get('aba') in ABAS else ('receita' if request.GET.get('repetir')
                                                                        else 'anamnese')
    leitura = a.finalizado or not request.pode_atender  # registro só para leitura
    if not request.pode_atender and aba not in ('registro', 'documentos'):
        aba = 'registro'
    elif a.finalizado and aba in ('anamnese', 'exame', 'conduta'):
        aba = 'documentos'
    elif not leitura and aba == 'registro':
        aba = 'anamnese'
    docs = list(Documento.objects.filter(atendimento=a).prefetch_related('itens__medicamento').order_by('data'))
    exames = {}
    for e in ExameLaboratorial.objects.filter(clinica=request.clinica, ativo=True):
        exames.setdefault(e.grupo or 'Outros', []).append(e)
    ctx = {
        'a': a, 'p': a.paciente, 'ag': a.agendamento, 'form': form, 'aba': aba, 'docs': docs,
        'leitura': leitura, 'pode_atender': request.pode_atender,
        'cids_sel': list(a.cids_secundarios.all()), 'linhas': _linhas_receita(request, a),
        'exames_catalogo': sorted(exames.items()), 'modelos': services.modelos_documento(request.clinica),
        'especialidades': Especialidade.objects.filter(clinica=request.clinica, ativo=True),
        'hoje': timezone.localdate(), 'cid_atual': a.cid_principal.codigo if a.cid_principal else '',
        **_resumo(a),
    }
    return render(request, 'consultorio/atendimento.html', ctx)


# ------------------------------------------------------------------ documentos
def _itens_receita(request):
    meds = {str(m.pk): m for m in Medicamento.objects.filter(
        clinica=request.clinica, pk__in=[x for x in request.POST.getlist('med_id') if x.isdigit()])}
    itens = []
    for mid, txt, qtd, pos in zip(request.POST.getlist('med_id'), request.POST.getlist('med_txt'),
                                  request.POST.getlist('quantidade'), request.POST.getlist('posologia')):
        med = meds.get(mid)
        itens.append({'medicamento': med, 'descricao': '' if med else txt, 'quantidade': qtd, 'posologia': pos})
    return itens


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


@somente_medico(acao='editar')
@require_POST
def emitir(request, pk, tipo):
    a = _atendimento(request, pk)
    P = request.POST
    modelo = ModeloDocumento.objects.filter(clinica=request.clinica, pk=_int(P.get('modelo')) or 0).first()
    aba = {'receita': 'receita', 'atestado': 'atestado', 'declaracao': 'atestado', 'exames': 'exames'}.get(
        tipo, 'outros')
    try:
        if tipo == 'receita':
            docs = services.prescrever(a, _itens_receita(request), P.get('orientacoes', ''))
        elif tipo == 'atestado':
            docs = [services.atestado(a, _int(P.get('dias')), parse_date(P.get('inicio', '')),
                                      P.get('cid', '').strip(), bool(P.get('incluir_cid')), P.get('texto', ''),
                                      modelo)]
        elif tipo == 'declaracao':
            docs = [services.declaracao(a, P.get('acompanhante', ''))]
        elif tipo == 'exames':
            docs = [services.pedido_exames(a, P.getlist('exame'), P.get('outros', ''), P.get('indicacao', ''),
                                           P.get('cid', '').strip())]
        elif tipo == 'encaminhamento':
            docs = [services.encaminhamento(a, P.get('destino', ''), P.get('motivo', ''), P.get('prioridade', ''),
                                            P.get('cid', '').strip())]
        elif tipo in services.TIPOS_LIVRES:
            docs = [services.documento_livre(a, tipo, P.get('texto', ''), P.get('titulo', ''), modelo)]
        else:
            raise ErroConsultorio('Tipo de documento inválido.')
    except ErroConsultorio as e:
        messages.error(request, str(e))
        return redirect(f"{reverse('consultorio:atendimento', args=[a.pk])}?aba={aba}")
    registrar(request, a.paciente, f'Consultório: {docs[0].get_tipo_display().lower()} emitido(a)')
    _avisos(request, docs)
    if len(docs) > 1:
        messages.info(request, 'Os medicamentos controlados foram para um receituário de controle especial separado.')
    nomes = ', '.join(d.titulo_exibicao for d in docs)
    messages.success(request, f'Emitido: {nomes}.')
    if P.get('imprimir'):
        ids = ','.join(str(d.pk) for d in docs)
        return redirect(f"{reverse('consultorio:imprimir', args=[a.pk])}?docs={ids}")
    return redirect(f"{reverse('consultorio:atendimento', args=[a.pk])}?aba=documentos")


def _avisos(request, docs):
    from documentos.views import _avisos_seguranca
    for d in docs:
        if d.tipo.startswith('receita'):
            _avisos_seguranca(request, d)


@somente_medico(acao='editar')
@require_POST
def excluir(request, pk, doc_pk):
    a = _atendimento(request, pk)
    doc = get_object_or_404(Documento, pk=doc_pk, atendimento=a)
    try:
        services.excluir_documento(doc)
        messages.success(request, 'Documento excluído.')
    except ErroConsultorio as e:
        messages.error(request, str(e))
    return redirect(f"{reverse('consultorio:atendimento', args=[a.pk])}?aba=documentos")


@somente_medico
def imprimir(request, pk):
    a = _atendimento(request, pk)
    docs = Documento.objects.filter(atendimento=a).select_related('clinica', 'medico', 'paciente').prefetch_related(
        'itens__medicamento').order_by('data', 'pk')
    ids = [int(x) for x in request.GET.get('docs', '').split(',') if x.isdigit()]
    if ids:
        docs = docs.filter(pk__in=ids)
    return render(request, 'consultorio/imprimir.html', {
        'a': a, 'docs': docs, 'c': request.clinica, 'assinar': bool(request.medico.assinatura)})

