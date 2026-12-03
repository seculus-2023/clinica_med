"""Conta hospitalar: diárias, medicamentos/materiais dispensados, lançamentos manuais, fechamento e faturamento
(guia TISS de resumo de internação para convênio, conta a receber para particular)."""
from collections import OrderedDict
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import ContaHospitalar, Internacao, ItemConta, Leito, PrecoHospitalar
from .services import ErroInternacao, _segmentos

ZERO = Decimal('0')
GRUPO_PRODUTO = {'medicamento': 'medicamento', 'material': 'material', 'insumo': 'material'}


def obter(internacao):
    conta, criada = ContaHospitalar.objects.get_or_create(
        internacao=internacao,
        defaults={'clinica': internacao.clinica, 'operadora': internacao.operadora, 'plano': internacao.plano})
    return conta


# ------------------------------------------------------------------ preços
def preco(clinica, operadora, grupo, acomodacao='', produto=None):
    """Preço da tabela hospitalar: primeiro o do convênio, depois o padrão."""
    qs = PrecoHospitalar.objects.filter(clinica=clinica, grupo=grupo, ativo=True)
    if grupo == 'diaria':
        qs = qs.filter(acomodacao=acomodacao)
    if produto is not None:
        qs = qs.filter(produto=produto)
    if operadora is not None:
        p = qs.filter(operadora=operadora).first()
        if p:
            return p
    return qs.filter(operadora__isnull=True).first()


# ------------------------------------------------------------------ diárias
def diarias(internacao):
    """Diárias por acomodação: censo às 24h de cada período em leito (mínimo de 1 diária na internação)."""
    fim = timezone.localdate(internacao.data_saida) if internacao.data_saida else timezone.localdate()
    contagem, ultima = OrderedDict(), None
    for _, leito, de, ate in _segmentos([internacao]):
        primeiro = timezone.localdate(de)
        ultimo = timezone.localdate(ate) if ate else fim
        n = max((ultimo - primeiro).days, 0)
        contagem[leito.acomodacao] = contagem.get(leito.acomodacao, 0) + n
        ultima = leito.acomodacao
    if ultima and sum(contagem.values()) == 0:
        contagem[ultima] = 1  # entrou e saiu no mesmo dia
    return OrderedDict((a, n) for a, n in contagem.items() if n)


# ------------------------------------------------------------------ atualização automática
def atualizar(conta, usuario=None):
    """Recalcula as diárias e traz o que a farmácia dispensou (descontando devoluções e estornos).
    Lançamentos manuais e preços ajustados nos itens da farmácia são preservados."""
    from farmacia.models import ItemDispensacao
    if conta.status != 'aberta':
        raise ErroInternacao('A conta está fechada: reabra para atualizar.')
    i = conta.internacao
    nomes = dict(Leito.ACOMODACOES)
    with transaction.atomic():
        conta = ContaHospitalar.objects.select_for_update().get(pk=conta.pk)
        conta.itens.filter(origem='diaria').delete()
        data = timezone.localdate(i.data_saida) if i.data_saida else timezone.localdate()
        for acomodacao, n in diarias(i).items():
            p = preco(conta.clinica, conta.operadora, 'diaria', acomodacao)
            ItemConta.objects.create(
                conta=conta, grupo='diaria', origem='diaria', acomodacao=acomodacao, data=data, quantidade=n,
                descricao=p.descricao if p else f'Diária de {nomes.get(acomodacao, acomodacao).lower()}',
                codigo=p.codigo if p else '', tabela=p.tabela_tiss if p else '', unidade='diária',
                valor_unitario=p.valor if p else ZERO, usuario=usuario)

        dispensados = (ItemDispensacao.objects.filter(dispensacao__prescricao_internacao__internacao=i)
                       .select_related('produto__medicamento', 'dispensacao'))
        existentes = {x.item_dispensacao_id: x for x in conta.itens.filter(origem='farmacia')}
        vistos = set()
        for d in dispensados:
            liquido = ZERO if d.dispensacao.status != 'concluida' else (d.quantidade or ZERO) - (d.devolvido or ZERO)
            atual = existentes.get(d.pk)
            if liquido <= 0:
                if atual:
                    atual.delete()
                continue
            vistos.add(d.pk)
            if atual:
                if atual.quantidade != liquido:
                    atual.quantidade = liquido
                    atual.save()
                continue
            prod = d.produto
            grupo = GRUPO_PRODUTO.get(prod.categoria, 'medicamento' if prod.medicamento_id else 'material')
            p = preco(conta.clinica, conta.operadora, grupo, produto=prod)
            ItemConta.objects.create(
                conta=conta, grupo=grupo, origem='farmacia', item_dispensacao=d,
                data=timezone.localdate(d.dispensacao.data), quantidade=liquido, unidade=prod.unidade,
                descricao=(p.descricao if p else prod.nome)[:150], codigo=p.codigo if p else (prod.codigo or '')[:12],
                tabela=p.tabela_tiss if p else ('00' if not prod.codigo else ''),
                valor_unitario=p.valor if p else (prod.custo_medio or ZERO), usuario=usuario)
        conta.itens.filter(origem='farmacia').exclude(item_dispensacao_id__in=vistos).delete()
        conta.atualizada_em = timezone.now()
        conta.save(update_fields=['atualizada_em', 'atualizado_em'])
        conta.recalcular()
    return conta


# ------------------------------------------------------------------ lançamentos manuais
def lancar(conta, usuario, grupo, descricao, quantidade, valor_unitario, data=None, codigo='', tabela='',
           medico=None, unidade=''):
    if conta.status != 'aberta':
        raise ErroInternacao('A conta está fechada: reabra para lançar.')
    if grupo not in dict(ItemConta._meta.get_field('grupo').choices):
        raise ErroInternacao('Grupo inválido.')
    if not (descricao or '').strip():
        raise ErroInternacao('Informe a descrição.')
    if quantidade is None or quantidade <= 0:
        raise ErroInternacao('Informe a quantidade.')
    if valor_unitario is None or valor_unitario < 0:
        raise ErroInternacao('Informe o valor.')
    item = ItemConta.objects.create(
        conta=conta, grupo=grupo, origem='manual', descricao=descricao.strip()[:150], quantidade=quantidade,
        valor_unitario=valor_unitario, data=data or timezone.localdate(), codigo=(codigo or '').strip()[:12],
        tabela=(tabela or '').strip()[:2], medico=medico, unidade=(unidade or '')[:20], usuario=usuario)
    conta.recalcular()
    return item


def ajustar(item, quantidade=None, valor_unitario=None):
    conta = item.conta
    if conta.status != 'aberta':
        raise ErroInternacao('A conta está fechada: reabra para ajustar.')
    if item.origem == 'diaria':
        raise ErroInternacao('A diária é calculada pela permanência: ajuste o valor na tabela de preços hospitalar.')
    if quantidade is not None:
        if item.origem == 'farmacia':
            raise ErroInternacao('A quantidade vem da farmácia: registre a devolução na dispensação.')
        if quantidade <= 0:
            raise ErroInternacao('Quantidade inválida.')
        item.quantidade = quantidade
    if valor_unitario is not None:
        if valor_unitario < 0:
            raise ErroInternacao('Valor inválido.')
        item.valor_unitario = valor_unitario
    item.save()
    conta.recalcular()
    return item


def remover(item):
    if item.conta.status != 'aberta':
        raise ErroInternacao('A conta está fechada: reabra para remover.')
    if item.origem != 'manual':
        raise ErroInternacao('Só lançamentos manuais podem ser removidos (diárias e farmácia são automáticos).')
    conta = item.conta
    item.delete()
    conta.recalcular()


# ------------------------------------------------------------------ fechamento e faturamento
def pendencias(conta):
    """Itens que impedem o fechamento (sem valor) e avisos do faturamento TISS."""
    erros, avisos = [], []
    if not conta.internacao.data_saida:
        erros.append('O paciente ainda está internado: registre a alta para fechar a conta.')
    if not conta.itens.exists():
        erros.append('A conta não tem itens.')
    for it in conta.itens.filter(valor_unitario__lte=0):
        erros.append(f'{it.descricao}: sem valor (cadastre na tabela de preços hospitalar ou ajuste o item).')
    if conta.operadora_id:
        i = conta.internacao
        if not i.carteirinha:
            erros.append('Convênio: informe o número da carteirinha na internação.')
        if not (i.cid_saida_id or i.cid_id):
            erros.append('Convênio: informe o CID (principal ou de saída) — obrigatório no resumo de internação.')
        for it in conta.itens.filter(Q(codigo='') | Q(tabela='00')):
            avisos.append(f'{it.descricao}: sem código TUSS (vai como tabela própria 00).')
    return erros, avisos


def fechar(conta, usuario):
    if conta.status != 'aberta':
        raise ErroInternacao('A conta não está aberta.')
    atualizar(conta, usuario)
    conta.refresh_from_db()
    erros, _ = pendencias(conta)
    if erros:
        raise ErroInternacao(' '.join(erros))
    conta.status, conta.fechada_em, conta.fechada_por = 'fechada', timezone.now(), usuario
    conta.save(update_fields=['status', 'fechada_em', 'fechada_por', 'atualizado_em'])
    return conta


def reabrir(conta):
    if conta.status != 'fechada':
        raise ErroInternacao('Só uma conta fechada (ainda não faturada) pode ser reaberta.')
    conta.status, conta.fechada_em, conta.fechada_por = 'aberta', None, None
    conta.save(update_fields=['status', 'fechada_em', 'fechada_por', 'atualizado_em'])
    return conta


def _procedimento_principal(conta):
    it = conta.itens.filter(grupo='procedimento').exclude(codigo='').first() or conta.itens.exclude(
        codigo='').first() or conta.itens.first()
    return it


def faturar(conta, usuario):
    """Convênio: gera a guia TISS de resumo de internação (entra no próximo lote da operadora).
    Particular: gera a conta a receber do paciente."""
    from convenios.models import GuiaTISS
    from financeiro.models import Lancamento
    if conta.status != 'fechada':
        raise ErroInternacao('Feche (confira) a conta antes de faturar.')
    i = conta.internacao
    with transaction.atomic():
        conta = ContaHospitalar.objects.select_for_update().get(pk=conta.pk)
        if conta.operadora_id:
            principal = _procedimento_principal(conta)
            cid = i.cid_saida or i.cid
            GuiaTISS.objects.create(
                clinica=conta.clinica, tipo='resumo_internacao', conta=conta, paciente=i.paciente, medico=i.medico,
                operadora=conta.operadora, plano=conta.plano, numero_guia=GuiaTISS.proximo_numero(conta.clinica),
                numero_guia_operadora=i.guia_operadora, senha=i.senha_autorizacao[:20],
                data_autorizacao=timezone.localdate(i.data_admissao), carteirinha=i.carteirinha,
                data_atendimento=timezone.localdate(i.data_saida), carater='2' if i.carater == 'urgencia' else '1',
                indicacao_clinica=i.motivo[:500], cid=(cid.codigo if cid else '')[:10],
                codigo_tabela=principal.tabela or '00', codigo_procedimento=(principal.codigo or 'CONTA')[:10],
                descricao_procedimento=f'Internação nº {i.numero}'[:150], quantidade=1,
                valor_unitario=conta.valor_total)
        else:
            conta.lancamento = Lancamento.objects.create(
                clinica=conta.clinica, tipo='receita', descricao=f'Conta hospitalar - internação nº {i.numero}',
                valor=conta.valor_total, vencimento=timezone.localdate(), paciente=i.paciente, criado_por=usuario,
                categoria=Lancamento.categoria_padrao(conta.clinica, 'receita', 'Internações'))
        conta.status, conta.faturada_em = 'faturada', timezone.now()
        conta.save(update_fields=['status', 'faturada_em', 'lancamento', 'atualizado_em'])
    return conta


def estornar_faturamento(conta):
    """Desfaz o faturamento enquanto a guia não entrou em lote / a cobrança não foi paga."""
    if conta.status != 'faturada':
        raise ErroInternacao('A conta não está faturada.')
    with transaction.atomic():
        from convenios.models import GuiaTISS
        conta = ContaHospitalar.objects.select_for_update().get(pk=conta.pk)
        guia = GuiaTISS.objects.filter(conta=conta).first()
        if guia is not None:
            if guia.lote_id or guia.status != 'aberta':
                raise ErroInternacao('A guia já está em lote: retire-a do lote antes de estornar.')
            guia.delete()
        if conta.lancamento_id:
            if conta.lancamento.status == 'pago':
                raise ErroInternacao('A cobrança já foi recebida: faça a devolução pelo financeiro.')
            conta.lancamento.status = 'cancelado'
            conta.lancamento.save(update_fields=['status'])
            conta.lancamento = None
        conta.status, conta.faturada_em = 'fechada', None
        conta.save(update_fields=['status', 'faturada_em', 'lancamento', 'atualizado_em'])
    return conta
