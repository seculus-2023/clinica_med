from datetime import timedelta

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

