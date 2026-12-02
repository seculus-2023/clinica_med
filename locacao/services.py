"""Regras do aluguel de salas/equipamentos: preço, disponibilidade, confirmação, financeiro e checklist."""
import math
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from contas.crud import moeda

from .models import (STATUS_ATIVOS, ChecklistItem, ConsumoMaterial, ItemComposicao, Locacao,
                     LocacaoEquipamento)

CATEGORIA_FINANCEIRA = 'Aluguel de salas e equipamentos'
CENTAVO = Decimal('0.01')


class ErroLocacao(Exception):
    pass


# --------------------------------------------------------------------------- preço
def quantidade_cobrada(recurso, modalidade, inicio, fim):
    """Quantidade de horas, períodos ou diárias cobradas no intervalo."""
    horas = Decimal((fim - inicio).total_seconds()) / 3600
    if modalidade == 'hora':
        return horas
    if modalidade == 'periodo':
        return Decimal(math.ceil(horas / Decimal(recurso.horas_periodo or 4)))
    ini, ult = timezone.localtime(inicio).date(), timezone.localtime(fim - timedelta(microseconds=1)).date()
    return Decimal((ult - ini).days + 1)


def calcular_valor(recurso, modalidade, inicio, fim):
    base = {'hora': recurso.valor_hora, 'periodo': recurso.valor_periodo, 'dia': recurso.valor_diaria}.get(modalidade)
    if base is None:
        rotulo = dict(Locacao.MODALIDADES).get(modalidade, modalidade).lower()
        raise ErroLocacao(f'{recurso} não é alugado(a) {rotulo}.')
    return (base * quantidade_cobrada(recurso, modalidade, inicio, fim)).quantize(CENTAVO)


# --------------------------------------------------------------------------- disponibilidade
def _intervalo_dia(data):
    ini = timezone.make_aware(datetime.combine(data, datetime.min.time()), timezone.get_current_timezone())
    return ini, ini + timedelta(days=1)


def locacoes_do_recurso(clinica, recurso):
    """Locações ativas em que o recurso está reservado (como sala principal ou equipamento adicional)."""
    return (Locacao.objects.filter(clinica=clinica, status__in=STATUS_ATIVOS)
            .filter(Q(recurso=recurso) | Q(equipamentos__recurso=recurso)).distinct())


def conflito(clinica, recurso, inicio, fim, medico=None, excluir=None):
    """Mensagem explicando por que o recurso não está livre no intervalo, ou '' se estiver livre."""
    from agenda.models import Agendamento, BloqueioAgenda

    folga = timedelta(minutes=recurso.intervalo_minutos or 0)
    locs = locacoes_do_recurso(clinica, recurso).filter(inicio__lt=fim + folga, fim__gt=inicio - folga)
    if excluir:
        locs = locs.exclude(pk=excluir)
    outra = locs.select_related('medico').first()
    if outra:
        extra = f' (com {recurso.intervalo_minutos} min de intervalo para preparo)' if folga else ''
        return f'{recurso} já está reservado(a) para {outra.medico} em {outra.periodo_txt}{extra}.'
    ags = Agendamento.objects.filter(clinica=clinica, recurso=recurso, inicio__lt=fim, fim__gt=inicio).exclude(
        status__in=('cancelado', 'faltou'))
    if medico:
        ags = ags.exclude(medico=medico)
    ag = ags.select_related('medico').first()
    if ag:
        return (f'{recurso} está reservado(a) para um atendimento de {ag.medico} às '
                f'{timezone.localtime(ag.inicio):%d/%m %H:%M}.')
    bloq = BloqueioAgenda.objects.filter(clinica=clinica, medico__isnull=True, inicio__lt=fim, fim__gt=inicio).first()
    if bloq:
        return f'Clínica fechada neste horário: {bloq}.'
    return ''


def locacao_de_outro(clinica, recurso, inicio, fim, medico):
    """Locação ativa de OUTRO profissional que ocupa o recurso (usada pela agenda de pacientes)."""
    if not recurso or not recurso.aluguel:
        return None
    return (locacoes_do_recurso(clinica, recurso).filter(inicio__lt=fim, fim__gt=inicio)
            .exclude(medico=medico).select_related('medico').first())


def ocupacao_do_dia(clinica, recurso, data, medico=None):
    """Faixas ocupadas do recurso no dia. Com `medico`, oculta o nome de outros locatários (app do médico)."""
    from agenda.models import Agendamento

    ini, fim = _intervalo_dia(data)
    faixas = []
    for loc in locacoes_do_recurso(clinica, recurso).filter(inicio__lt=fim, fim__gt=ini).select_related('medico'):
        minha = medico is not None and loc.medico_id == medico.pk
        faixas.append({'inicio': loc.inicio, 'fim': loc.fim, 'locacao': loc, 'minha': minha,
                       'rotulo': ('Sua reserva' if minha else 'Ocupado') if medico else
                       f'{loc.medico} ({loc.get_status_display().lower()})'})
    for ag in (Agendamento.objects.filter(clinica=clinica, recurso=recurso, inicio__lt=fim, fim__gt=ini)
               .exclude(status__in=('cancelado', 'faltou')).select_related('medico')):
        if any(f['locacao'].medico_id == ag.medico_id and f['inicio'] <= ag.inicio and ag.fim <= f['fim']
               for f in faixas):
            continue  # atendimento do próprio locatário dentro da reserva
        faixas.append({'inicio': ag.inicio, 'fim': ag.fim, 'locacao': None, 'minha': False,
                       'rotulo': 'Ocupado' if medico else f'Atendimento - {ag.medico}'})
    return sorted(faixas, key=lambda f: f['inicio'])


def recursos_para(clinica, medico):
    from agenda.models import Recurso
    qs = (Recurso.objects.filter(clinica=clinica, aluguel=True, ativo=True)
          .prefetch_related('medicos_autorizados', 'especialidades_autorizadas', 'composicao_itens'))
    return [r for r in qs if r.autorizado(medico)]


# --------------------------------------------------------------------------- reserva
def validar(loc, equipamentos=(), app=False):
    r = loc.recurso
    if not loc.inicio or not loc.fim or loc.fim <= loc.inicio:
        raise ErroLocacao('O término deve ser depois do início.')
    if not (r.aluguel and r.ativo):
        raise ErroLocacao(f'{r} não está disponível para aluguel.')
    if not r.autorizado(loc.medico):
        raise ErroLocacao(f'{loc.medico} não está autorizado(a) a alugar {r}.')
    if app and loc.inicio < timezone.now():
        raise ErroLocacao('Escolha um horário futuro.')
    calcular_valor(r, loc.modalidade, loc.inicio, loc.fim)
    for eq in equipamentos:
        if eq.pk == r.pk or not (eq.aluguel and eq.ativo and eq.tipo == 'equipamento'):
            raise ErroLocacao(f'{eq} não pode ser alugado como equipamento adicional.')
        if not eq.autorizado(loc.medico):
            raise ErroLocacao(f'{loc.medico} não está autorizado(a) a alugar {eq}.')
    for rec in [r, *equipamentos]:
        msg = conflito(loc.clinica, rec, loc.inicio, loc.fim, medico=loc.medico, excluir=loc.pk)
        if msg:
            raise ErroLocacao(msg)


def _valor_equipamento(eq, loc):
    try:
        return calcular_valor(eq, loc.modalidade, loc.inicio, loc.fim)
    except ErroLocacao:  # equipamento sem preço nessa modalidade: usa a hora, senão é cortesia
        return calcular_valor(eq, 'hora', loc.inicio, loc.fim) if eq.valor_hora is not None else Decimal('0')


@transaction.atomic
def salvar(loc, equipamentos=None, usuario=None, confirmar_agora=False, app=False):
    """Valida, precifica e grava a locação. `equipamentos=None` mantém os adicionais atuais."""
    from agenda.models import Recurso

    novo = loc.pk is None
    if not novo and loc.status not in ('solicitada', 'confirmada'):
        raise ErroLocacao('Só é possível alterar locações solicitadas ou confirmadas.')
    if equipamentos is None:
        equipamentos = [e.recurso for e in loc.equipamentos.select_related('recurso')] if loc.pk else []
    elif not novo and loc.status == 'confirmada':
        atuais = set(loc.equipamentos.values_list('recurso_id', flat=True))
        if atuais != {e.pk for e in equipamentos} and loc.checklist.exclude(situacao='pendente').exists():
            raise ErroLocacao('O checklist já começou a ser conferido: cancele e faça nova reserva para trocar '
                              'os equipamentos.')
    # trava as linhas dos recursos para duas reservas simultâneas não pegarem o mesmo horário
    list(Recurso.objects.select_for_update().filter(pk__in=[loc.recurso_id, *[e.pk for e in equipamentos]]))
    validar(loc, equipamentos, app=app)

    loc.valor_sala = calcular_valor(loc.recurso, loc.modalidade, loc.inicio, loc.fim)
    valores = {e.pk: _valor_equipamento(e, loc) for e in equipamentos}
    loc.valor_equipamentos = sum(valores.values(), Decimal('0'))
    bruto = loc.valor_sala + loc.valor_equipamentos
    loc.desconto = min(max(loc.desconto or Decimal('0'), Decimal('0')), bruto)
    loc.valor = bruto - loc.desconto
    if novo:
        loc.criado_por = usuario
        loc.origem = 'app_medico' if app else 'recepcao'
        loc.status = 'solicitada'
    loc.save()
    loc.equipamentos.exclude(recurso__in=equipamentos).delete()
    for e in equipamentos:
        LocacaoEquipamento.objects.update_or_create(locacao=loc, recurso=e, defaults={'valor': valores[e.pk]})

    if loc.status == 'confirmada':
        sincronizar_financeiro(loc, usuario)
        if not loc.checklist.exclude(situacao='pendente').exists():
            loc.checklist.all().delete()
            gerar_checklist(loc)
    elif novo:
        if confirmar_agora or (app and loc.recurso.aprovacao_automatica):
            confirmar(loc, usuario)
        elif app:
            _alertar_equipe(loc, f'Aluguel solicitado: {loc.recurso} - {loc.medico}',
                            f'{loc.periodo_txt} · {moeda(loc.valor)}. Confirme ou recuse a solicitação.')
    return loc


@transaction.atomic
def confirmar(loc, usuario=None):
    if loc.status != 'solicitada':
        raise ErroLocacao('Só solicitações podem ser confirmadas.')
    validar(loc, [e.recurso for e in loc.equipamentos.select_related('recurso')])
    loc.status, loc.confirmado_em, loc.confirmado_por = 'confirmada', timezone.now(), usuario
    loc.save(update_fields=['status', 'confirmado_em', 'confirmado_por', 'atualizado_em'])
    sincronizar_financeiro(loc, usuario)
    gerar_checklist(loc)
    _avisar_medico(loc, 'Aluguel confirmado',
                   f'Sua reserva de {loc.recurso} em {loc.periodo_txt} está confirmada. '
                   f'Valor: {moeda(loc.valor)}.')
    return loc


def recusar(loc, usuario=None, motivo=''):
    if loc.status != 'solicitada':
        raise ErroLocacao('Só solicitações podem ser recusadas.')
    loc.status, loc.motivo = 'recusada', motivo[:250]
    loc.save(update_fields=['status', 'motivo', 'atualizado_em'])
    _avisar_medico(loc, 'Aluguel não aprovado',
                   f'Sua solicitação de {loc.recurso} em {loc.periodo_txt} não foi aprovada.'
                   + (f' Motivo: {motivo}' if motivo else ''))
    return loc


def multa_prevista(loc, quando=None):
    """Multa se a locação for cancelada agora (0 se ainda dentro do prazo sem custo)."""
    r = loc.recurso
    if loc.status != 'confirmada' or not r.multa_cancelamento:
        return Decimal('0')
    quando = quando or timezone.now()
    if quando < loc.inicio - timedelta(hours=r.cancelamento_horas):
        return Decimal('0')
    return (loc.valor * r.multa_cancelamento / 100).quantize(CENTAVO)


@transaction.atomic
def cancelar(loc, usuario=None, motivo='', pelo_medico=False):
    """Cancela; se estiver fora do prazo, o lançamento pendente vira a multa. Devolve aviso para a tela."""
    if loc.status not in ('solicitada', 'confirmada'):
        raise ErroLocacao('Esta locação não pode mais ser cancelada.')
    loc.multa = multa_prevista(loc)
    loc.status, loc.motivo, loc.cancelado_em = 'cancelada', motivo[:250], timezone.now()
    loc.save(update_fields=['status', 'motivo', 'cancelado_em', 'multa', 'atualizado_em'])
    aviso = ''
    lan = loc.lancamento
    if lan and lan.status == 'pendente':
        if loc.multa:
            lan.valor = loc.multa
            lan.descricao = f'Multa de cancelamento - {_descricao(loc)}'[:200]
            lan.save(update_fields=['valor', 'descricao', 'atualizado_em'])
            aviso = f'Multa de cancelamento de {moeda(loc.multa)} mantida no financeiro.'
        else:
            lan.status = 'cancelado'
            lan.save(update_fields=['status', 'atualizado_em'])
    elif lan and lan.status == 'pago':
        aviso = 'O aluguel já foi recebido: faça a devolução/estorno no financeiro, se for o caso.'
    texto = f'{loc.recurso} em {loc.periodo_txt}' + (f' · multa {moeda(loc.multa)}' if loc.multa else '')
    if pelo_medico:
        _alertar_equipe(loc, f'Aluguel cancelado pelo profissional: {loc.medico}', texto)
    else:
        _avisar_medico(loc, 'Aluguel cancelado', f'A reserva de {texto} foi cancelada pela clínica.'
                       + (f' Motivo: {motivo}' if motivo else ''))
    return aviso


def entregar(loc, usuario=None):
    if loc.status != 'confirmada':
        raise ErroLocacao('Só locações confirmadas podem ser entregues.')
    if not loc.preparo_completo:
        raise ErroLocacao('Confira todos os itens do checklist de preparo antes de entregar a sala.')
    loc.status, loc.entregue_em = 'em_uso', timezone.now()
    loc.save(update_fields=['status', 'entregue_em', 'atualizado_em'])
    return loc


def devolver(loc, usuario=None):
    if loc.status != 'em_uso':
        raise ErroLocacao('Só locações em uso podem ser devolvidas.')
    if not loc.devolucao_completa:
        raise ErroLocacao('Confira todos os itens do checklist de devolução.')
    if loc.exige_consumo and not loc.consumo_registrado_em:
        raise ErroLocacao('Informe os materiais consumidos (ou "Nenhum material consumido") antes da devolução.')
    loc.status, loc.devolvido_em = 'concluida', timezone.now()
    loc.save(update_fields=['status', 'devolvido_em', 'atualizado_em'])
    problemas = loc.checklist.filter(situacao='problema')
    if problemas.exists():
        _alertar_equipe(loc, f'Problemas na devolução: {loc.recurso}',
                        '; '.join(f'{i.descricao}: {i.observacao or "sem detalhe"}' for i in problemas))
    return loc


# --------------------------------------------------------------------------- financeiro
def _descricao(loc):
    return f'Aluguel {loc.recurso} - {loc.periodo_txt} ({loc.medico})'


def sincronizar_financeiro(loc, usuario=None):
    """Cria ou atualiza a conta a receber do locatário (só mexe em lançamento pendente)."""
    from financeiro.models import Lancamento

    lan = loc.lancamento
    venc = timezone.localtime(loc.inicio).date()
    if lan is None:
        if loc.valor <= 0:
            return None
        return Lancamento.objects.create(
            clinica=loc.clinica, tipo='receita', descricao=_descricao(loc)[:200], valor=loc.valor, vencimento=venc,
            categoria=Lancamento.categoria_padrao(loc.clinica, 'receita', CATEGORIA_FINANCEIRA),
            medico=loc.medico, fornecedor=loc.medico.nome[:150], locacao=loc, criado_por=usuario)
    if lan.status == 'pago':
        if lan.valor != loc.valor:
            raise ErroLocacao('O aluguel já foi recebido no financeiro: o valor não pode mais ser alterado.')
        return lan
    if loc.valor <= 0:
        lan.status = 'cancelado'
        lan.save(update_fields=['status', 'atualizado_em'])
        return None
    lan.valor, lan.vencimento, lan.descricao = loc.valor, venc, _descricao(loc)[:200]
    lan.save(update_fields=['valor', 'vencimento', 'descricao', 'atualizado_em'])
    return lan


# --------------------------------------------------------------------------- materiais consumidos
CATEGORIA_MATERIAIS = 'Materiais consumidos em salas alugadas'


def preco_material(produto, recurso):
    if produto.preco_cobranca is not None:
        return produto.preco_cobranca
    acrescimo = Decimal(recurso.acrescimo_materiais or 0)
    return (produto.custo_medio * (1 + acrescimo / 100)).quantize(CENTAVO)


def materiais_previstos(loc):
    """Materiais de estoque da composição (sala + equipamentos), com a franquia somada por produto."""
    recursos = [loc.recurso_id, *loc.equipamentos.values_list('recurso_id', flat=True)]
    por_produto = {}
    for i in ItemComposicao.objects.filter(recurso_id__in=recursos, produto__isnull=False).select_related('produto'):
        p = por_produto.setdefault(i.produto_id, {'produto': i.produto, 'quantidade': Decimal('0'),
                                                  'inclusa': Decimal('0')})
        p['quantidade'] += i.quantidade
        p['inclusa'] += i.quantidade_inclusa
    return list(por_produto.values())


def _franquia_restante(loc, produto):
    previsto = next((p['inclusa'] for p in materiais_previstos(loc) if p['produto'].pk == produto.pk), Decimal('0'))
    usada = sum((c.inclusa for c in loc.consumos.filter(produto=produto)), Decimal('0'))
    return max(previsto - usada, Decimal('0'))


def _checar_materiais_editaveis(loc):
    if loc.status not in ('em_uso', 'concluida'):
        raise ErroLocacao('O consumo de materiais é informado com a sala em uso ou na devolução.')
    lan = loc.lancamento_materiais
    if lan and lan.status == 'pago':
        raise ErroLocacao('Os materiais desta locação já foram recebidos no financeiro.')


@transaction.atomic
def registrar_consumo(loc, itens, usuario=None):
    """`itens` = [(produto, quantidade)]. Baixa no estoque, aplica a franquia e atualiza a cobrança.

    Lista sem quantidades registra "nenhum material consumido". Devolve avisos de estoque.
    """
    from contas.models import Lembrete
    from estoque.models import MovimentoEstoque

    _checar_materiais_editaveis(loc)
    avisos, novos = [], 0
    quando = timezone.localtime(loc.inicio)
    for produto, qtd in itens:
        qtd = Decimal(qtd or 0)
        if qtd <= 0:
            continue
        if produto.clinica_id != loc.clinica_id:
            raise ErroLocacao('Produto de outra clínica.')
        inclusa = min(qtd, _franquia_restante(loc, produto))
        unit = preco_material(produto, loc.recurso)
        lote = (produto.movimentos.filter(tipo='entrada', validade__gte=timezone.localdate())
                .order_by('validade').first())
        mov = MovimentoEstoque.objects.create(
            clinica=loc.clinica, produto=produto, tipo='saida', quantidade=qtd, usuario=usuario,
            custo_unitario=produto.custo_medio, lote=lote.lote if lote else '',
            validade=lote.validade if lote else None,
            motivo=f'Aluguel {loc.recurso} {quando:%d/%m/%Y} - {loc.medico}'[:250])
        ConsumoMaterial.objects.create(clinica=loc.clinica, locacao=loc, produto=produto, quantidade=qtd,
                                       inclusa=inclusa, valor_unitario=unit,
                                       valor=((qtd - inclusa) * unit).quantize(CENTAVO), movimento=mov,
                                       usuario=usuario)
        novos += 1
        produto.refresh_from_db()
        if produto.saldo < 0:
            avisos.append(f'{produto.nome}: estoque ficou negativo ({produto.saldo:g} {produto.unidade}).')
        elif produto.abaixo_minimo:
            avisos.append(f'{produto.nome}: abaixo do estoque mínimo.')
            Lembrete.objects.create(clinica=loc.clinica, origem='estoque_min',
                                    titulo=f'Estoque mínimo: {produto.nome}'[:150],
                                    mensagem=f'Saldo atual {produto.saldo} {produto.unidade} '
                                             f'(mínimo {produto.estoque_minimo}).',
                                    link=reverse('estoque:produto_kardex', args=[produto.pk]))
    loc.consumo_registrado_em = loc.consumo_registrado_em or timezone.now()
    loc.save(update_fields=['consumo_registrado_em', 'atualizado_em'])
    lan = sincronizar_materiais(loc, usuario)
    if lan and novos:
        itens_txt = '; '.join(f'{c.quantidade:g} {c.produto.nome}' for c in loc.consumos.select_related('produto'))
        _avisar_medico(loc, 'Materiais consumidos',
                       f'Materiais usados em {loc.recurso} ({loc.periodo_txt}): {itens_txt}. '
                       f'Total cobrado: {moeda(lan.valor)}.')
    return avisos


@transaction.atomic
def remover_consumo(consumo):
    loc = consumo.locacao
    _checar_materiais_editaveis(loc)
    produto = consumo.produto
    if consumo.movimento_id:
        consumo.movimento.delete()  # devolve ao estoque (recalcula o saldo)
    consumo.delete()
    # a franquia pode ter sido usada pela linha removida: redistribui nas restantes do mesmo produto
    restantes = list(loc.consumos.filter(produto=produto).order_by('id'))
    for c in restantes:
        c.inclusa = Decimal('0')
        c.save(update_fields=['inclusa'])
    for c in restantes:
        c.inclusa = min(c.quantidade, _franquia_restante(loc, produto))
        c.valor = ((c.quantidade - c.inclusa) * c.valor_unitario).quantize(CENTAVO)
        c.save(update_fields=['inclusa', 'valor'])
    sincronizar_materiais(loc)


def sincronizar_materiais(loc, usuario=None):
    """Conta a receber dos materiais, separada da do aluguel (só altera se estiver pendente)."""
    from financeiro.models import Lancamento

    total = loc.valor_materiais
    lan = loc.lancamento_materiais
    descricao = f'Materiais - {_descricao(loc)}'[:200]
    if lan is None or lan.status == 'cancelado':
        if total <= 0:
            return None
        lan = Lancamento.objects.create(
            clinica=loc.clinica, tipo='receita', descricao=descricao, valor=total,
            vencimento=max(timezone.localdate(), timezone.localtime(loc.inicio).date()),
            categoria=Lancamento.categoria_padrao(loc.clinica, 'receita', CATEGORIA_MATERIAIS),
            medico=loc.medico, fornecedor=loc.medico.nome[:150], locacao=loc, criado_por=usuario)
        loc.lancamento_materiais = lan
        loc.save(update_fields=['lancamento_materiais', 'atualizado_em'])
        return lan
    if total <= 0:
        lan.status = 'cancelado'
        lan.save(update_fields=['status', 'atualizado_em'])
        return None
    lan.valor, lan.descricao = total, descricao
    lan.save(update_fields=['valor', 'descricao', 'atualizado_em'])
    return lan


# --------------------------------------------------------------------------- checklist
PREPARO_PADRAO = 'Sala limpa, higienizada e organizada'
DEVOLUCAO_PADRAO = 'Sala devolvida limpa e organizada'


def gerar_checklist(loc):
    if loc.checklist.exists():
        return
    itens, ordem = [], 0

    def add(fase, categoria, descricao, quantidade=1, produto=None):
        nonlocal ordem
        ordem += 1
        itens.append(ChecklistItem(locacao=loc, fase=fase, categoria=categoria, descricao=descricao[:150],
                                   quantidade=quantidade, produto=produto, ordem=ordem))

    recursos = [loc.recurso] + [e.recurso for e in loc.equipamentos.select_related('recurso')]
    comp = list(ItemComposicao.objects.filter(recurso__in=recursos).select_related('produto', 'recurso')
                .order_by('recurso_id', 'ordem', 'id'))
    if loc.recurso.tipo == 'sala' and not any(i.categoria == 'preparo' and i.recurso_id == loc.recurso_id
                                               for i in comp):
        add('preparo', 'preparo', PREPARO_PADRAO)
    for i in comp:
        add('preparo', i.categoria, i.descricao, i.quantidade, i.produto)
    for e in recursos[1:]:
        add('preparo', 'equipamento', f'{e} na sala e funcionando')
    if loc.recurso.tipo == 'sala':
        add('devolucao', 'preparo', DEVOLUCAO_PADRAO)
    for i in comp:
        if i.conferir_devolucao and i.categoria != 'preparo':
            add('devolucao', i.categoria, i.descricao, i.quantidade, i.produto)
    for e in recursos[1:]:
        add('devolucao', 'equipamento', f'{e} devolvido(a) em bom estado')
    ChecklistItem.objects.bulk_create(itens)


def marcar_item(item, situacao, usuario=None, observacao=''):
    loc = item.locacao
    fase_aberta = {'preparo': ('confirmada',), 'devolucao': ('em_uso',)}[item.fase]
    if loc.status not in fase_aberta:
        raise ErroLocacao('Este checklist não pode ser alterado na situação atual da locação.')
    if situacao not in dict(ChecklistItem.SITUACOES):
        raise ErroLocacao('Situação inválida.')
    if situacao == 'problema' and not observacao.strip():
        raise ErroLocacao('Descreva o problema encontrado.')
    item.situacao, item.observacao = situacao, observacao.strip()[:250]
    item.conferido_por = usuario if situacao != 'pendente' else None
    item.conferido_em = timezone.now() if situacao != 'pendente' else None
    item.save()
    if item.fase == 'preparo':
        pronto = loc.preparo_completo and not loc.checklist.filter(fase='preparo', situacao='problema').exists()
        loc.preparo_ok_em = timezone.now() if pronto else None
        loc.save(update_fields=['preparo_ok_em', 'atualizado_em'])
    return item


# --------------------------------------------------------------------------- avisos
def _avisar_medico(loc, assunto, mensagem):
    from notificacoes.services import enfileirar

    med = loc.medico
    if not (med.celular or med.email):
        return []
    link = settings.SITE_URL.rstrip('/') + reverse('areamedica:locacoes')
    return enfileirar(loc.clinica, med.nome, telefone=med.celular, email=med.email, sms=False,
                      assunto=f'{assunto} - {loc.clinica.nome}',
                      mensagem=f'Olá {med.nome}! {mensagem}\nAcompanhe no app: {link}', evento='locacao')


def _alertar_equipe(loc, titulo, texto):
    from contas.models import Lembrete

    Lembrete.objects.create(clinica=loc.clinica, origem='locacao', titulo=titulo[:150], mensagem=texto,
                            link=reverse('locacao:detalhe', args=[loc.pk]))
