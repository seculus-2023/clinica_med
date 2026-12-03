"""Dispensação da farmácia para pacientes internados, a partir da prescrição médica de internação."""
from decimal import Decimal

from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from .models import ItemDispensacao
from .services import ErroFarmacia, dispensar, produtos_farmacia

ZERO = Decimal('0')
TIPOS_DISPENSAVEIS = ('medicamento', 'solucao')


def _itens_dispensaveis(prescricao):
    return [it for it in prescricao.itens.select_related('medicamento')
            if it.tipo in TIPOS_DISPENSAVEIS and not it.suspenso]


def _dispensado_por_item(itens):
    """{item_id: quantidade líquida dispensada (sem estornos e devoluções)}"""
    linhas = (ItemDispensacao.objects.filter(item_internacao__in=itens, dispensacao__status='concluida')
              .values('item_internacao').annotate(q=Sum(F('quantidade') - F('devolvido'))))
    return {x['item_internacao']: x['q'] or ZERO for x in linhas}


def prescricoes_ativas(clinica):
    """Prescrições vigentes de pacientes internados, com a situação da dispensação."""
    from internacao.models import Prescricao
    agora = timezone.now()
    qs = (Prescricao.objects.filter(clinica=clinica, status='ativa', fim__gt=agora, internacao__status='ativa')
          .select_related('internacao__paciente', 'internacao__leito__unidade', 'medico')
          .order_by('internacao__leito__unidade__ordem', 'internacao__leito__unidade__nome',
                    'internacao__leito__codigo'))
    res = []
    for p in qs:
        itens = _itens_dispensaveis(p)
        disp = _dispensado_por_item(itens)
        # itens com horário definem a situação; os "se necessário" são dispensados quando a enfermagem pedir
        exigidos = [it for it in itens if it.frequencia != 'sn'] or itens
        faltam = [it for it in exigidos if disp.get(it.pk, ZERO) <= 0]
        res.append({'p': p, 'itens': len(itens), 'faltam': len(faltam),
                    'situacao': 'sem_itens' if not itens else ('pendente' if len(faltam) == len(exigidos)
                                                                else 'parcial' if faltam else 'atendida')})
    return res


def linhas(prescricao):
    """Uma linha por item dispensável: produto sugerido, horários pendentes, já dispensado e já administrado."""
    clinica = prescricao.clinica
    agora = timezone.now()
    itens = _itens_dispensaveis(prescricao)
    disp = _dispensado_por_item(itens)
    contagens = {x['item']: x for x in prescricao.internacao.doses.filter(item__in=itens).values('item').annotate(
        pendentes=Count('id', filter=Q(status='pendente', horario__gte=agora)),
        administradas=Count('id', filter=Q(status='administrado')))}
    produtos = produtos_farmacia(clinica)
    por_medicamento = {}
    for prod in produtos:
        if prod.medicamento_id:
            por_medicamento.setdefault(prod.medicamento_id, []).append(prod)
    res = []
    for it in itens:
        c = contagens.get(it.pk, {})
        candidatos = por_medicamento.get(it.medicamento_id, []) if it.medicamento_id else []
        dispensado = disp.get(it.pk, ZERO)
        pendentes = c.get('pendentes', 0)
        sugestao = pendentes if it.frequencia != 'sn' else 0
        res.append({'item': it, 'produto': candidatos[0] if candidatos else None, 'pendentes': pendentes,
                    'administradas': c.get('administradas', 0), 'dispensado': dispensado,
                    'quantidade': Decimal(sugestao) if dispensado <= 0 else ZERO,
                    'marcado': dispensado <= 0 and sugestao > 0 and bool(candidatos)})
    return res


def dispensar_prescricao(prescricao, usuario, escolhas, observacoes=''):
    """escolhas: [{'item': ItemPrescrito, 'produto': Produto, 'quantidade': Decimal, 'lote': str|None}]"""
    from internacao.models import ItemPrescrito
    i = prescricao.internacao
    if not i.ativa:
        raise ErroFarmacia('A internação está encerrada.')
    if prescricao.status != 'ativa':
        raise ErroFarmacia('Esta prescrição foi substituída ou encerrada: dispense pela prescrição atual.')
    itens = []
    for e in escolhas:
        it = e['item']
        if not isinstance(it, ItemPrescrito) or it.prescricao_id != prescricao.pk:
            raise ErroFarmacia('Item não pertence a esta prescrição.')
        if it.suspenso:
            raise ErroFarmacia(f'{it.nome}: item suspenso pelo médico.')
        if e.get('produto') is None:
            raise ErroFarmacia(f'{it.nome}: escolha o produto do estoque.')
        itens.append({'produto': e['produto'], 'quantidade': e['quantidade'], 'lote': e.get('lote'),
                      'posologia': f'{it.nome} - {it.resumo}'[:300], 'item_internacao': it})
    if not itens:
        raise ErroFarmacia('Marque ao menos um item para dispensar.')
    obs = f'Internação nº {i.numero} - leito {i.leito}'
    if observacoes.strip():
        obs += f'\n{observacoes.strip()}'
    return dispensar(prescricao.clinica, usuario, i.paciente, itens, finalidade='administracao',
                     prescricao_internacao=prescricao, observacoes=obs)
