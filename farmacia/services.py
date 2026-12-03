"""Regras da farmácia: saldo por lote, FEFO, dispensação, devolução, estorno e livro de controlados."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Max, Q
from django.urls import reverse
from django.utils import timezone

from estoque.models import MovimentoEstoque, Produto

from .models import Devolucao, Dispensacao, ItemDispensacao

ZERO = Decimal('0')


class ErroFarmacia(Exception):
    pass


def produtos_farmacia(clinica):
    """Produtos dispensáveis: categoria medicamento ou vinculados a um medicamento do cadastro."""
    return Produto.objects.filter(clinica=clinica, ativo=True).filter(
        Q(categoria='medicamento') | Q(medicamento__isnull=False)).select_related('medicamento')


def eh_controlado(produto):
    return bool(produto.medicamento_id and produto.medicamento.controlado)


# ------------------------------------------------------------------ saldo por lote
def saldos_por_lote(clinica, produtos):
    """{produto_id: [{'lote', 'validade', 'saldo', 'vencido'}]} em ordem FEFO (validade mais próxima primeiro).

    O saldo do produto é a referência: saídas lançadas sem lote consomem os lotes mais antigos, e entradas sem
    lote formam o grupo "sem lote".
    """
    produtos = list(produtos)
    hoje = timezone.localdate()
    ids = [p.pk for p in produtos]
    grupos = defaultdict(dict)
    movs = MovimentoEstoque.objects.filter(clinica=clinica, produto_id__in=ids).values_list(
        'produto_id', 'lote', 'validade', 'tipo', 'quantidade')
    for pid, lote, validade, tipo, qtd in movs:
        chave = (lote or '').strip()
        g = grupos[pid].setdefault(chave, {'lote': chave, 'validade': None, 'saldo': ZERO})
        if tipo in MovimentoEstoque.ENTRADAS:
            g['saldo'] += qtd
            if validade and tipo == 'entrada' and (g['validade'] is None or validade < g['validade']):
                g['validade'] = validade
        else:
            g['saldo'] -= qtd
        if validade and g['validade'] is None:
            g['validade'] = validade
    resultado = {}
    for p in produtos:
        lotes = list(grupos.get(p.pk, {}).values())
        sem_lote = next((g for g in lotes if not g['lote']), None)
        if sem_lote is None:
            sem_lote = {'lote': '', 'validade': None, 'saldo': ZERO}
            lotes.append(sem_lote)
        # saídas sem lote (ou além do lote) consomem primeiro o grupo "sem lote" e depois os lotes mais antigos
        excesso = sum((g['saldo'] for g in lotes if g['saldo'] > 0), ZERO) - (p.saldo or ZERO)
        for g in lotes:
            if g['saldo'] < 0:
                g['saldo'] = ZERO
        ordem = [sem_lote] + sorted((g for g in lotes if g['lote']), key=_chave_fefo)
        for g in ordem:
            if excesso <= 0:
                break
            tira = min(g['saldo'], excesso)
            g['saldo'] -= tira
            excesso -= tira
        if excesso < 0:
            sem_lote['saldo'] += -excesso
        validos = [g for g in sorted(lotes, key=_chave_fefo) if g['saldo'] > 0]
        for g in validos:
            g['vencido'] = bool(g['validade'] and g['validade'] < hoje)
            g['dias'] = (g['validade'] - hoje).days if g['validade'] else None
        resultado[p.pk] = validos
    return resultado


def _chave_fefo(g):
    return (g['validade'] is None, g['validade'] or timezone.localdate(), not g['lote'], g['lote'])


def alocar(lotes, quantidade, lote_escolhido=None):
    """Distribui a quantidade entre os lotes (FEFO), ignorando vencidos. Devolve [(lote, qtd)]."""
    if lote_escolhido is not None:
        g = next((x for x in lotes if x['lote'] == lote_escolhido), None)
        if g is None:
            raise ErroFarmacia(f'Lote "{lote_escolhido or "sem lote"}" sem saldo.')
        if g['vencido']:
            raise ErroFarmacia(f'Lote {g["lote"]} vencido em {g["validade"]:%d/%m/%Y}: não pode ser dispensado.')
        if g['saldo'] < quantidade:
            raise ErroFarmacia(f'Lote {g["lote"] or "sem lote"} tem só {_fmt(g["saldo"])}.')
        return [(g, quantidade)]
    falta, partes = quantidade, []
    for g in lotes:
        if g['vencido'] or falta <= 0:
            continue
        tira = min(g['saldo'], falta)
        partes.append((g, tira))
        falta -= tira
    if falta > 0:
        disponivel = sum((g['saldo'] for g in lotes if not g['vencido']), ZERO)
        raise ErroFarmacia(f'Saldo insuficiente (disponível fora de vencidos: {_fmt(disponivel)}).')
    return partes


def _fmt(v):
    v = Decimal(v).normalize()
    return f'{v:f}'.replace('.', ',')


# ------------------------------------------------------------------ dispensação
def proximo_numero(clinica):
    return (Dispensacao.objects.filter(clinica=clinica).aggregate(n=Max('numero'))['n'] or 0) + 1


def dispensar(clinica, usuario, paciente, itens, cobrar=False, **dados):
    """Registra a saída para o paciente e baixa o estoque.

    itens: [{'produto': Produto, 'quantidade': Decimal, 'lote': str|None (None = automático/FEFO),
             'posologia': str, 'valor_unitario': Decimal, 'item_prescricao': ItemPrescricao|None}]
    """
    if not itens:
        raise ErroFarmacia('Inclua ao menos um medicamento.')
    finalidade = dados.get('finalidade') or 'entrega'
    with transaction.atomic():
        produtos = Produto.objects.select_for_update(of=('self',)).filter(
            clinica=clinica, pk__in={i['produto'].pk for i in itens}).select_related('medicamento')
        produtos = {p.pk: p for p in produtos}
        # o saldo dos lotes é abatido a cada item, para o mesmo medicamento repetido em várias linhas
        saldos = saldos_por_lote(clinica, produtos.values())
        planos, erros = [], []
        for n, it in enumerate(itens, 1):
            prod = produtos.get(it['produto'].pk)
            qtd = it.get('quantidade') or ZERO
            if prod is None or not prod.ativo:
                erros.append(f'Item {n}: produto inativo ou de outra clínica.')
                continue
            if qtd <= 0:
                erros.append(f'Item {n} ({prod.nome}): informe uma quantidade maior que zero.')
                continue
            try:
                partes = alocar(saldos[prod.pk], qtd, it.get('lote'))
            except ErroFarmacia as e:
                erros.append(f'{prod.nome}: {e}')
                continue
            for g, q in partes:
                g['saldo'] -= q
            saldos[prod.pk] = [g for g in saldos[prod.pk] if g['saldo'] > 0]
            planos.append((prod, it, partes))
        if erros:
            raise ErroFarmacia(' '.join(erros))

        controlado = any(eh_controlado(p) for p, _, _ in planos)
        if controlado:
            if not (dados.get('prescricao') or dados.get('prescricao_internacao') or dados.get('receita_numero')):
                raise ErroFarmacia('Medicamento controlado: vincule a receita do sistema ou informe o nº da receita/'
                                   'notificação retida.')
            if not (dados.get('prescricao') or dados.get('prescricao_internacao') or dados.get('medico')
                    or dados.get('prescritor_externo')):
                raise ErroFarmacia('Medicamento controlado: informe o prescritor.')
            if finalidade == 'entrega' and not (dados.get('retirado_documento') or paciente.cpf or paciente.rg):
                raise ErroFarmacia('Medicamento controlado: informe o documento (RG/CPF) de quem retirou.')

        for chave in ('prescricao', 'prescricao_internacao'):
            if dados.get(chave) and not dados.get('medico'):
                dados['medico'] = dados[chave].medico
        campos = {k: dados.get(k) for k in ('prescricao', 'prescricao_internacao', 'medico', 'prescritor_externo', 'prescritor_registro',
                                            'receita_numero', 'receita_data', 'retirado_por', 'retirado_documento',
                                            'observacoes', 'data') if dados.get(k) not in (None, '')}
        disp = Dispensacao.objects.create(clinica=clinica, numero=proximo_numero(clinica), paciente=paciente,
                                          finalidade=finalidade, usuario=usuario, **campos)
        total = ZERO
        data_mov = timezone.localtime(disp.data).date()
        rotulo = 'Dispensação' if finalidade == 'entrega' else 'Administração na clínica'
        for prod, it, partes in planos:
            for g, q in partes:
                mov = MovimentoEstoque.objects.create(
                    clinica=clinica, produto=prod, tipo='dispensacao', quantidade=q, data=data_mov,
                    custo_unitario=prod.custo_medio, lote=g['lote'], validade=g['validade'], paciente=paciente,
                    usuario=usuario, motivo=f'{rotulo} nº {disp.numero}')
                item = ItemDispensacao.objects.create(
                    dispensacao=disp, produto=prod, lote=g['lote'], validade=g['validade'], quantidade=q,
                    posologia=(it.get('posologia') or '')[:300], valor_unitario=it.get('valor_unitario') or ZERO,
                    controlado=eh_controlado(prod), item_prescricao=it.get('item_prescricao'),
                    item_internacao=it.get('item_internacao'), movimento=mov)
                total += item.total
        disp.valor_total = total
        if cobrar and total > 0:
            from financeiro.models import Lancamento
            disp.lancamento = Lancamento.objects.create(
                clinica=clinica, tipo='receita', descricao=f'Farmácia - dispensação nº {disp.numero}',
                valor=total, vencimento=data_mov, paciente=paciente, criado_por=usuario,
                categoria=Lancamento.categoria_padrao(clinica, 'receita', 'Venda de medicamentos'))
        disp.save(update_fields=['valor_total', 'lancamento', 'atualizado_em'])
    _avisar_minimo(clinica, produtos.values())
    return disp


def _avisar_minimo(clinica, produtos):
    from contas.models import Lembrete
    for p in produtos:
        p.refresh_from_db()
        if p.abaixo_minimo:
            Lembrete.objects.create(clinica=clinica, origem='estoque_min', titulo=f'Estoque mínimo: {p.nome}',
                                    mensagem=f'Saldo atual {p.saldo} {p.unidade} (mínimo {p.estoque_minimo}).',
                                    link=reverse('estoque:produto_kardex', args=[p.pk]))


def devolver(item, quantidade, destino, usuario, motivo=''):
    disp = item.dispensacao
    if disp.estornada:
        raise ErroFarmacia('Dispensação estornada.')
    if quantidade is None or quantidade <= 0:
        raise ErroFarmacia('Informe a quantidade devolvida.')
    if quantidade > item.pode_devolver:
        raise ErroFarmacia(f'{item.produto.nome}: no máximo {_fmt(item.pode_devolver)} pode ser devolvido.')
    hoje = timezone.localdate()
    if destino == 'estoque' and item.validade and item.validade < hoje:
        raise ErroFarmacia(f'{item.produto.nome}: lote vencido não volta ao estoque; registre como descarte.')
    with transaction.atomic():
        mov = None
        if destino == 'estoque':
            mov = MovimentoEstoque.objects.create(
                clinica=disp.clinica, produto=item.produto, tipo='devolucao', quantidade=quantidade, data=hoje,
                custo_unitario=item.produto.custo_medio, lote=item.lote, validade=item.validade,
                paciente=disp.paciente, usuario=usuario,
                motivo=f'Devolução da dispensação nº {disp.numero}' + (f' - {motivo}' if motivo else ''))
        dev = Devolucao.objects.create(clinica=disp.clinica, item=item, quantidade=quantidade, destino=destino,
                                       motivo=motivo[:250], movimento=mov, usuario=usuario, data=hoje)
        item.devolvido = (item.devolvido or ZERO) + quantidade
        item.save(update_fields=['devolvido'])
    return dev


def estornar(disp, usuario, motivo):
    """Desfaz uma dispensação lançada por engano: o estoque volta e a cobrança pendente é cancelada."""
    if disp.estornada:
        raise ErroFarmacia('Dispensação já estornada.')
    if not motivo.strip():
        raise ErroFarmacia('Informe o motivo do estorno.')
    if Devolucao.objects.filter(item__dispensacao=disp).exists():
        raise ErroFarmacia('Há devoluções registradas: o estorno não é permitido.')
    aviso = ''
    with transaction.atomic():
        for item in disp.itens.select_related('movimento'):
            if item.movimento_id:
                item.movimento.delete()
        disp.status, disp.estornado_em, disp.estorno_motivo = 'estornada', timezone.now(), motivo.strip()[:250]
        disp.save(update_fields=['status', 'estornado_em', 'estorno_motivo', 'atualizado_em'])
        lanc = disp.lancamento
        if lanc and lanc.status == 'pendente':
            lanc.status = 'cancelado'
            lanc.save(update_fields=['status'])
        elif lanc and lanc.status == 'pago':
            aviso = 'A cobrança já foi recebida: faça a devolução do valor pelo financeiro.'
    return aviso


# ------------------------------------------------------------------ receitas e controlados
def receitas_pendentes(clinica, dias=30, paciente=None):
    """Receitas recentes com medicamento disponível na farmácia e ainda não dispensadas."""
    from documentos.models import Documento
    desde = timezone.now() - timedelta(days=dias)
    meds = set(produtos_farmacia(clinica).exclude(medicamento__isnull=True).values_list('medicamento_id', flat=True))
    qs = Documento.objects.filter(clinica=clinica, tipo__in=('receita', 'receita_especial'), data__gte=desde,
                                  itens__medicamento_id__in=meds).exclude(
        dispensacoes__status='concluida').select_related('paciente', 'medico').distinct().order_by('-data')
    if paciente:
        qs = qs.filter(paciente=paciente)
    return qs


def itens_da_receita(clinica, documento):
    """Sugestão de itens a partir da receita: cada item com medicamento ligado a um produto da farmácia."""
    por_med = {}
    for p in produtos_farmacia(clinica).exclude(medicamento__isnull=True).order_by('-saldo'):
        por_med.setdefault(p.medicamento_id, p)
    linhas = []
    for ip in documento.itens.select_related('medicamento'):
        prod = por_med.get(ip.medicamento_id)
        ja = sum((i.quantidade - i.devolvido for i in ip.dispensacoes.filter(dispensacao__status='concluida')), ZERO)
        linhas.append({'item': ip, 'produto': prod, 'quantidade': _quantidade_sugerida(ip.quantidade),
                       'posologia': ip.posologia, 'ja_dispensado': ja})
    return linhas


def _quantidade_sugerida(texto):
    import re
    m = re.search(r'\d+(?:[.,]\d+)?', texto or '')
    return Decimal(m.group().replace(',', '.')) if m else Decimal('1')


def livro_controlados(clinica, inicio, fim):
    """Escrituração dos controlados no período: saldo anterior, entradas e saídas com paciente e receita."""
    produtos = Produto.objects.filter(clinica=clinica, medicamento__controlado=True).select_related(
        'medicamento').order_by('nome')
    livro = []
    for p in produtos:
        movs = p.movimentos.all()
        anteriores = movs.filter(data__lt=inicio)
        saldo = sum((m.quantidade * m.sinal for m in anteriores), ZERO)
        periodo = list(movs.filter(data__gte=inicio, data__lte=fim).select_related(
            'paciente', 'item_dispensacao__dispensacao__medico', 'devolucao_farmacia').order_by('data', 'id'))
        if not periodo and not saldo:
            continue
        linhas, atual, ent, sai = [], saldo, ZERO, ZERO
        for m in periodo:
            atual += m.quantidade * m.sinal
            if m.sinal > 0:
                ent += m.quantidade
            else:
                sai += m.quantidade
            item = getattr(m, 'item_dispensacao', None)
            linhas.append({'m': m, 'saldo': atual, 'disp': item.dispensacao if item else None})
        livro.append({'produto': p, 'saldo_anterior': saldo, 'entradas': ent, 'saidas': sai, 'saldo_final': atual,
                      'linhas': linhas})
    return livro
