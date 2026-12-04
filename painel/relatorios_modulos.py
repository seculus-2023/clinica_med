"""Relatórios dos módulos hospitalares e de apoio (internação, farmácia, enfermagem, convênios, locação,
prontuário e documentos) e a visão geral da clínica. Cada função devolve (cabeçalho, linhas, total)."""
from collections import OrderedDict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from contas.crud import moeda
from contas.permissoes import medico_restrito, tem_permissao


def _pct(a, b):
    return f'{a * 100 / b:.1f}%' if b else '-'


def _data(d):
    return d.strftime('%d/%m/%Y') if d else ''


def _dh(dt):
    return timezone.localtime(dt).strftime('%d/%m/%Y %H:%M') if dt else ''


def _qtd(n):
    """Quantidade sem casas decimais inúteis: 2.00 -> 2, 1.50 -> 1,5."""
    n = Decimal(n or 0).normalize()
    return f'{n:f}'.replace('.', ',')


def _filtro_medico(qs, request, campo='medico'):
    """Médico com acesso só à própria agenda vê só o que é dele; os demais podem filtrar pelo profissional."""
    restrito = medico_restrito(request)
    if restrito:
        return qs.filter(**{campo: restrito})
    if request.GET.get('medico'):
        return qs.filter(**{f'{campo}_id': request.GET['medico']})
    return qs


# ------------------------------------------------------------------ internação
def internacoes(c, ini, fim, ini_dt, fim_dt, request):
    from internacao.models import Internacao
    qs = _filtro_medico(Internacao.objects.filter(clinica=c, data_admissao__gte=ini_dt, data_admissao__lt=fim_dt)
                        .select_related('paciente', 'medico', 'leito__unidade', 'operadora', 'cid'), request)
    cab = ['Nº', 'Admissão', 'Paciente', 'Médico', 'Unidade / leito', 'Tipo', 'Caráter', 'Convênio', 'CID',
           'Saída', 'Tipo de saída', 'Dias']
    linhas = [[i.numero, _dh(i.data_admissao), i.paciente.nome, i.medico.nome,
               f'{i.leito.unidade.nome} / {i.leito.codigo}', i.get_tipo_display(), i.get_carater_display(),
               i.operadora.nome if i.operadora else 'Particular', i.cid.codigo if i.cid else '',
               _dh(i.data_saida) or 'Internado', i.get_tipo_saida_display(), i.dias] for i in qs.order_by('data_admissao')]
    total = ['Total', f'{len(linhas)} internação(ões)', '', '', '', '', '', '', '', '', '',
             f'média {sum(l[-1] for l in linhas) / len(linhas):.1f}'.replace('.', ',')] if linhas else None
    return cab, linhas, total


def indicadores_hospitalares(c, ini, fim, ini_dt, fim_dt, request):
    """Indicadores clássicos de internação (padrão ANS/CQH) no período."""
    from internacao.models import Internacao, Leito
    hoje = timezone.localdate()
    ate = min(fim, hoje)
    dias_periodo = max((ate - ini).days + 1, 0)
    leitos = Leito.objects.filter(clinica=c, ativo=True).exclude(status__in=Leito.INDISPONIVEIS)
    n_leitos = leitos.count()

    no_periodo = Internacao.objects.filter(clinica=c, data_admissao__lt=fim_dt).filter(
        Q(data_saida__isnull=True) | Q(data_saida__gte=ini_dt))
    pacientes_dia = 0
    for adm, saida in no_periodo.values_list('data_admissao', 'data_saida'):
        entrada = timezone.localdate(adm)
        termino = timezone.localdate(saida) if saida else ate + timedelta(days=1)
        dias = (min(termino, ate + timedelta(days=1)) - max(entrada, ini)).days
        pacientes_dia += max(dias, 1 if entrada >= ini else 0)

    admissoes = Internacao.objects.filter(clinica=c, data_admissao__gte=ini_dt, data_admissao__lt=fim_dt)
    saidas = list(Internacao.objects.filter(clinica=c, data_saida__gte=ini_dt, data_saida__lt=fim_dt))
    obitos = sum(1 for i in saidas if i.obito)
    leitos_dia = n_leitos * dias_periodo
    permanencia = sum(i.dias for i in saidas) / len(saidas) if saidas else 0

    linhas = [
        ['Leitos operacionais (hoje)', n_leitos],
        ['Admissões no período', admissoes.count()],
        ['  Urgência / emergência', admissoes.filter(carater='urgencia').count()],
        ['  Eletivas', admissoes.filter(carater='eletiva').count()],
        ['Saídas no período (altas, transferências e óbitos)', len(saidas)],
        ['Pacientes-dia', pacientes_dia],
        ['Leitos-dia', leitos_dia],
        ['Taxa de ocupação', _pct(pacientes_dia, leitos_dia)],
        ['Média de permanência (dias)', f'{permanencia:.1f}'.replace('.', ',') if saidas else '-'],
        ['Giro de leito (saídas por leito)', f'{len(saidas) / n_leitos:.2f}'.replace('.', ',') if n_leitos else '-'],
        ['Taxa de mortalidade hospitalar', f'{_pct(obitos, len(saidas))} ({obitos})'],
    ]
    nomes = dict(Internacao.SAIDAS)
    por_tipo = OrderedDict()
    for i in saidas:
        por_tipo[i.tipo_saida] = por_tipo.get(i.tipo_saida, 0) + 1
    for tipo, n in sorted(por_tipo.items(), key=lambda x: -x[1]):
        linhas.append([f'  Saída: {nomes.get(tipo, tipo or "Não informada")}', n])
    linhas.append(['Situação atual dos leitos', ''])
    for r in (Leito.objects.filter(clinica=c, ativo=True).values('unidade__nome')
              .annotate(n=Count('id'), ocup=Count('id', filter=Q(status='ocupado'))).order_by('unidade__ordem',
                                                                                               'unidade__nome')):
        linhas.append([f'  {r["unidade__nome"]}', f'{r["ocup"]} ocupado(s) de {r["n"]} ({_pct(r["ocup"], r["n"])})'])
    return ['Indicador', 'Valor'], linhas, None


# ------------------------------------------------------------------ farmácia
def dispensacoes(c, ini, fim, ini_dt, fim_dt, request):
    from farmacia.models import Dispensacao
    qs = (Dispensacao.objects.filter(clinica=c, data__gte=ini_dt, data__lt=fim_dt)
          .select_related('paciente', 'medico').annotate(n_itens=Count('itens')).order_by('data'))
    cab = ['Nº', 'Data/hora', 'Paciente', 'Finalidade', 'Prescritor', 'Receita', 'Itens', 'Situação', 'Valor']
    linhas = [[d.numero, _dh(d.data), d.paciente.nome, d.get_finalidade_display(),
               d.medico.nome if d.medico else d.prescritor_externo, d.receita_numero, d.n_itens,
               d.get_status_display(), moeda(d.valor_total)] for d in qs]
    validas = [d for d in qs if d.status == 'concluida']
    total = ['Total', f'{len(validas)} concluída(s)', '', '', '', '', sum(d.n_itens for d in validas), '',
             moeda(sum(d.valor_total for d in validas))] if linhas else None
    return cab, linhas, total


def medicamentos_dispensados(c, ini, fim, ini_dt, fim_dt, request):
    """Consumo por produto (curva ABC pelo valor): o que mais sai da farmácia no período."""
    from farmacia.models import ItemDispensacao
    itens = ItemDispensacao.objects.filter(dispensacao__clinica=c, dispensacao__status='concluida',
                                           dispensacao__data__gte=ini_dt, dispensacao__data__lt=fim_dt
                                           ).select_related('produto')
    por = OrderedDict()
    for i in itens:
        r = por.setdefault(i.produto, {'disp': set(), 'qtd': Decimal(0), 'dev': Decimal(0), 'valor': Decimal(0),
                                       'controlado': False})
        r['disp'].add(i.dispensacao_id)
        r['qtd'] += i.quantidade
        r['dev'] += i.devolvido
        r['valor'] += (i.quantidade - i.devolvido) * i.valor_unitario
        r['controlado'] |= i.controlado
    ordenados = sorted(por.items(), key=lambda x: (-x[1]['valor'], -x[1]['qtd']))
    total_valor = sum(r['valor'] for _, r in ordenados)
    cab = ['Produto', 'Controlado', 'Dispensações', 'Quantidade', 'Devolvido', 'Consumo líquido', 'Valor',
           '% do valor', 'Curva']
    linhas, acumulado = [], Decimal(0)
    for p, r in ordenados:
        anterior = acumulado * 100 / total_valor if total_valor else 0  # quem cruza os 80% ainda é A
        acumulado += r['valor']
        curva = 'A' if anterior < 80 else ('B' if anterior < 95 else 'C')
        linhas.append([p.nome, 'Sim' if r['controlado'] else '', len(r['disp']), f"{_qtd(r['qtd'])} {p.unidade}",
                       _qtd(r['dev']), _qtd(r['qtd'] - r['dev']), moeda(r['valor']),
                       _pct(r['valor'], total_valor) if total_valor else '-', curva if total_valor else '-'])
    total = ['Total', '', '', '', '', '', moeda(total_valor), '', ''] if linhas else None
    return cab, linhas, total


def controlados(c, ini, fim, ini_dt, fim_dt, request):
    """Livro de escrituração dos medicamentos controlados (Portaria 344/98) em formato de planilha."""
    from farmacia.services import livro_controlados
    cab = ['Medicamento', 'Data', 'Movimento', 'Entrada', 'Saída', 'Saldo', 'Paciente', 'Prescritor / receita']
    linhas = []
    for bloco in livro_controlados(c, ini, fim):
        p = bloco['produto']
        linhas.append([p.nome.upper(), _data(ini), 'Saldo anterior', '', '', _qtd(bloco['saldo_anterior']), '', ''])
        for ln in bloco['linhas']:
            m, disp = ln['m'], ln['disp']
            entrada = m.sinal > 0
            prescritor = ''
            if disp:
                prescritor = ' - '.join(x for x in [disp.medico.nome if disp.medico else disp.prescritor_externo,
                                                     disp.receita_numero and f'receita {disp.receita_numero}'] if x)
            linhas.append([p.nome, _data(m.data), m.get_tipo_display(), _qtd(m.quantidade) if entrada else '',
                           '' if entrada else _qtd(m.quantidade), _qtd(ln['saldo']),
                           m.paciente.nome if m.paciente else '', prescritor])
        linhas.append([f'Total {p.nome}', '', '', _qtd(bloco['entradas']), _qtd(bloco['saidas']),
                       _qtd(bloco['saldo_final']), '', ''])
    return cab, linhas, None


# ------------------------------------------------------------------ enfermagem (escala)
def horas_enfermagem(c, ini, fim, ini_dt, fim_dt, request):
    """Horas escaladas no mês da data inicial (a escala é mensal)."""
    from escala.services import horas_mes
    competencia = ini.replace(day=1)
    dados = horas_mes(c, competencia, so_publicadas=not tem_permissao(request, 'escala', 'editar'))
    cab = [f'Profissional ({competencia:%m/%Y})', 'Categoria', 'Setor(es)', 'Plantões', 'Horas', 'Horas noturnas',
           'Carga mensal', 'Saldo', 'Faltas', 'Ausências']
    fmt = lambda h: f'{h:.1f}'.replace('.', ',')  # noqa: E731
    linhas = [[r['p'].nome, r['p'].get_categoria_display(), r['setores'], r['plantoes'], fmt(r['horas']),
               fmt(r['noturnas']), r['p'].carga_mensal, fmt(r['saldo']), r['faltas'], r['ausencias']] for r in dados]
    total = ['Total', f'{len(linhas)} profissional(is)', '', sum(r['plantoes'] for r in dados),
             fmt(sum(r['horas'] for r in dados)), fmt(sum(r['noturnas'] for r in dados)), '', '',
             sum(r['faltas'] for r in dados), ''] if linhas else None
    return cab, linhas, total


def faltas_enfermagem(c, ini, fim, ini_dt, fim_dt, request):
    from escala.models import Alocacao
    qs = (Alocacao.objects.filter(escala__clinica=c, data__range=(ini, fim), turno__isnull=False)
          .filter(Q(falta=True) | Q(cobertura=True))
          .select_related('profissional', 'turno', 'escala__setor').order_by('data', 'turno__inicio'))
    cab = ['Data', 'Setor', 'Turno', 'Profissional', 'Categoria', 'Ocorrência', 'Observação']
    linhas = [[_data(a.data), a.escala.setor.nome, a.turno.nome, a.profissional.nome,
               a.profissional.get_categoria_display(), 'Falta' if a.falta else 'Cobertura', a.observacao] for a in qs]
    faltas = sum(1 for a in qs if a.falta)
    total = ['Total', '', '', '', '', f'{faltas} falta(s) / {len(linhas) - faltas} cobertura(s)', ''] if linhas else None
    return cab, linhas, total


# ------------------------------------------------------------------ convênios
def guias_tiss(c, ini, fim, ini_dt, fim_dt, request):
    from convenios.models import GuiaTISS
    qs = _filtro_medico(GuiaTISS.objects.filter(clinica=c, data_atendimento__range=(ini, fim))
                        .select_related('operadora', 'paciente', 'medico', 'lote'), request).order_by('data_atendimento')
    cab = ['Atendimento', 'Tipo', 'Guia', 'Operadora', 'Paciente', 'Profissional', 'Procedimento', 'Lote', 'Situação',
           'Valor', 'Pago', 'Glosado']
    linhas = [[_data(g.data_atendimento), g.get_tipo_display(), g.numero_guia, g.operadora.nome, g.paciente.nome,
               g.medico.nome if g.medico else '', f'{g.codigo_procedimento} {g.descricao_procedimento}',
               g.lote.numero if g.lote else '', g.get_status_display(), moeda(g.valor_total),
               moeda(g.valor_pago) if g.valor_pago is not None else '', moeda(g.valor_glosado) if g.valor_glosado else '']
              for g in qs]
    validas = [g for g in qs if g.status != 'cancelada']
    total = ['Total', f'{len(validas)} guia(s)', '', '', '', '', '', '', '',
             moeda(sum(g.valor_total for g in validas)), moeda(sum(g.valor_pago or 0 for g in validas)),
             moeda(sum(g.valor_glosado for g in validas))] if linhas else None
    return cab, linhas, total


def glosas(c, ini, fim, ini_dt, fim_dt, request):
    """Faturamento, recebimento e glosa por operadora."""
    from convenios.models import GuiaTISS
    qs = _filtro_medico(GuiaTISS.objects.filter(clinica=c, data_atendimento__range=(ini, fim))
                        .exclude(status='cancelada'), request)
    cab = ['Operadora', 'Guias', 'A faturar', 'Faturado (enviado)', 'Recebido', 'Glosado', '% de glosa',
           'Guias glosadas']
    linhas, tot = [], {'n': 0, 'aberto': 0, 'fat': 0, 'pago': 0, 'glosa': 0, 'ng': 0}
    for r in qs.values('operadora__nome').annotate(
            n=Count('id'), aberto=Sum('valor_total', filter=Q(status__in=('aberta', 'em_lote'))),
            fat=Sum('valor_total', filter=~Q(status__in=('aberta', 'em_lote'))), pago=Sum('valor_pago'),
            glosa=Sum('valor_glosado'), ng=Count('id', filter=Q(valor_glosado__gt=0))).order_by('operadora__nome'):
        r = {k: (r[k] or 0) if k != 'operadora__nome' else r[k] for k in r}
        for k in tot:
            tot[k] += r[k]
        linhas.append([r['operadora__nome'], r['n'], moeda(r['aberto']), moeda(r['fat']), moeda(r['pago']),
                       moeda(r['glosa']), _pct(r['glosa'], r['fat']), r['ng']])
    total = ['Total', tot['n'], moeda(tot['aberto']), moeda(tot['fat']), moeda(tot['pago']), moeda(tot['glosa']),
             _pct(tot['glosa'], tot['fat']), tot['ng']] if linhas else None
    return cab, linhas, total


# ------------------------------------------------------------------ autorizações de pagamento
def autorizacoes_pagamento(c, ini, fim, ini_dt, fim_dt, request):
    """Pedidos de autorização de pagamento (despesas acima do limite) feitos no período."""
    from financeiro.models import AutorizacaoPagamento
    qs = AutorizacaoPagamento.objects.filter(clinica=c, criado_em__gte=ini_dt, criado_em__lt=fim_dt).select_related(
        'lancamento__categoria', 'solicitado_por', 'decidido_por').order_by('criado_em')
    situacao = request.GET.get('situacao')
    if situacao in ('pendente', 'autorizado', 'negado'):
        qs = qs.filter(status=situacao)
    cab = ['Solicitado em', 'Solicitante', 'Despesa', 'Categoria', 'Fornecedor', 'Vencimento', 'Valor',
           'Limite', 'Situação', 'Autorizado / negado por', 'Data e hora da autorização', 'Observação']
    linhas = [[_dh(a.criado_em), str(a.solicitado_por or ''), a.lancamento.descricao,
               str(a.lancamento.categoria or ''), a.lancamento.fornecedor, _data(a.lancamento.vencimento),
               moeda(a.valor), moeda(a.limite), a.get_status_display(), str(a.decidido_por or ''),
               _dh(a.decidido_em), a.observacao] for a in qs]
    aut = [a for a in qs if a.status == 'autorizado']
    total = ['Total', f'{len(linhas)} pedido(s)', '', '', '', '', moeda(sum(a.valor for a in qs)), '',
             f'{len(aut)} autorizado(s)', '', '', f'autorizado: {moeda(sum(a.valor for a in aut))}'] if linhas else None
    return cab, linhas, total


# ------------------------------------------------------------------ locação de salas
def locacoes(c, ini, fim, ini_dt, fim_dt, request):
    from locacao.models import Locacao
    qs = _filtro_medico(Locacao.objects.filter(clinica=c, inicio__gte=ini_dt, inicio__lt=fim_dt)
                        .select_related('recurso', 'medico'), request).order_by('inicio')
    cab = ['Início', 'Término', 'Sala / equipamento', 'Profissional', 'Finalidade', 'Horas', 'Situação', 'Valor',
           'Multa']
    linhas = [[_dh(x.inicio), timezone.localtime(x.fim).strftime('%H:%M'), x.recurso.nome, x.medico.nome,
               x.finalidade, f'{x.horas:.1f}'.replace('.', ','), x.get_status_display(), moeda(x.valor),
               moeda(x.multa) if x.multa else ''] for x in qs]
    validas = [x for x in qs if x.status not in ('cancelada', 'recusada')]
    total = ['Total', '', '', f'{len(validas)} locação(ões) válidas', '',
             f'{sum(x.horas for x in validas):.1f}'.replace('.', ','), '', moeda(sum(x.valor for x in validas)),
             moeda(sum(x.multa for x in qs))] if linhas else None
    return cab, linhas, total


# ------------------------------------------------------------------ prontuário e documentos
def diagnosticos(c, ini, fim, ini_dt, fim_dt, request):
    """Perfil epidemiológico: CID principal dos atendimentos (só contagens, sem dados de pacientes)."""
    from prontuario.models import Atendimento
    qs = _filtro_medico(Atendimento.objects.filter(clinica=c, data__gte=ini_dt, data__lt=fim_dt), request)
    total_at = qs.count()
    cab = ['CID', 'Descrição', 'Atendimentos', 'Pacientes', '% dos atendimentos']
    linhas = [[r['cid_principal__codigo'], r['cid_principal__nome'], r['n'], r['pac'], _pct(r['n'], total_at)]
              for r in qs.filter(cid_principal__isnull=False).values('cid_principal__codigo', 'cid_principal__nome')
              .annotate(n=Count('id'), pac=Count('paciente', distinct=True)).order_by('-n', 'cid_principal__codigo')]
    sem = qs.filter(cid_principal__isnull=True).count()
    if sem:
        linhas.append(['-', 'Sem CID informado', sem, '', _pct(sem, total_at)])
    total = ['Total', '', total_at, '', ''] if linhas else None
    return cab, linhas, total


def documentos_emitidos(c, ini, fim, ini_dt, fim_dt, request):
    from documentos.models import Documento
    qs = _filtro_medico(Documento.objects.filter(clinica=c, data__gte=ini_dt, data__lt=fim_dt), request)
    nomes = dict(Documento._meta.get_field('tipo').choices)
    cab = ['Tipo de documento', 'Profissional', 'Quantidade', 'Pacientes']
    linhas = [[nomes.get(r['tipo'], r['tipo']), r['medico__nome'], r['n'], r['pac']]
              for r in qs.values('tipo', 'medico__nome').annotate(n=Count('id'), pac=Count('paciente', distinct=True))
              .order_by('tipo', '-n')]
    total = ['Total', '', sum(l[2] for l in linhas), ''] if linhas else None
    return cab, linhas, total


# ------------------------------------------------------------------ visão geral
def visao_geral(c, ini, fim, ini_dt, fim_dt, request):
    """Os números principais de cada área no período (só das áreas que o usuário pode ver)."""
    linhas = []

    def secao(titulo, modulo):
        ok = tem_permissao(request, modulo)
        if ok:
            linhas.append([titulo.upper(), ''])
        return ok

    if secao('Agenda e atendimento', 'agenda'):
        from agenda.models import Agendamento
        ags = Agendamento.objects.filter(clinica=c, inicio__gte=ini_dt, inicio__lt=fim_dt)
        st = dict(ags.values_list('status').annotate(n=Count('id')))
        validos = sum(st.values()) - st.get('cancelado', 0)
        linhas += [['Agendamentos', sum(st.values())],
                   ['Atendimentos concluídos', st.get('concluido', 0)],
                   ['Taxa de comparecimento', _pct(st.get('concluido', 0), validos)],
                   ['Faltas (no-show)', f"{st.get('faltou', 0)} ({_pct(st.get('faltou', 0), validos)})"]]
    if secao('Prontuário e documentos', 'prontuario'):
        from documentos.models import Documento
        from prontuario.models import Atendimento
        linhas += [['Atendimentos registrados no prontuário',
                    Atendimento.objects.filter(clinica=c, data__gte=ini_dt, data__lt=fim_dt).count()],
                   ['Documentos emitidos (receitas, atestados...)',
                    Documento.objects.filter(clinica=c, data__gte=ini_dt, data__lt=fim_dt).count()]]
    if secao('Pacientes', 'cadastros'):
        from cadastros.models import Paciente
        linhas += [['Novos pacientes', Paciente.objects.filter(clinica=c, criado_em__gte=ini_dt,
                                                               criado_em__lt=fim_dt).count()],
                   ['Pacientes ativos (total)', Paciente.objects.filter(clinica=c, ativo=True).count()]]
    if secao('Financeiro', 'financeiro'):
        from financeiro.models import Lancamento
        pagos = Lancamento.objects.filter(clinica=c, status='pago', data_pagamento__range=(ini, fim))
        rec = pagos.filter(tipo='receita').aggregate(s=Sum('valor'))['s'] or 0
        desp = pagos.filter(tipo='despesa').aggregate(s=Sum('valor'))['s'] or 0
        vencidas = Lancamento.objects.filter(clinica=c, tipo='receita', status='pendente',
                                             vencimento__lt=timezone.localdate()).aggregate(s=Sum('valor'))['s'] or 0
        linhas += [['Receitas recebidas', moeda(rec)], ['Despesas pagas', moeda(desp)],
                   ['Resultado do caixa', moeda(rec - desp)], ['Receitas vencidas em aberto (total)', moeda(vencidas)]]
    if secao('Convênios (TISS)', 'convenios'):
        from convenios.models import GuiaTISS
        gs = GuiaTISS.objects.filter(clinica=c, data_atendimento__range=(ini, fim)).exclude(status='cancelada')
        ag = gs.aggregate(v=Sum('valor_total'), g=Sum('valor_glosado'))
        linhas += [['Guias emitidas', gs.count()], ['Valor das guias', moeda(ag['v'] or 0)],
                   ['Glosado', f"{moeda(ag['g'] or 0)} ({_pct(ag['g'] or 0, ag['v'] or 0)})"]]
    if secao('Internação', 'internacao'):
        from internacao.models import Internacao
        ind = dict(indicadores_hospitalares(c, ini, fim, ini_dt, fim_dt, request)[1])
        linhas += [['Internados agora', Internacao.objects.filter(clinica=c, status='ativa').count()]]
        linhas += [[k, ind[k]] for k in ('Admissões no período', 'Saídas no período (altas, transferências e óbitos)',
                                         'Taxa de ocupação', 'Média de permanência (dias)',
                                         'Taxa de mortalidade hospitalar')]
    if secao('Farmácia', 'farmacia'):
        from farmacia.models import Dispensacao
        ds = Dispensacao.objects.filter(clinica=c, status='concluida', data__gte=ini_dt, data__lt=fim_dt)
        linhas += [['Dispensações', ds.count()],
                   ['Valor dispensado', moeda(ds.aggregate(s=Sum('valor_total'))['s'] or 0)]]
    if secao('Estoque', 'estoque'):
        from estoque.models import Produto
        prods = list(Produto.objects.filter(clinica=c, ativo=True))
        linhas += [['Produtos abaixo do estoque mínimo', sum(1 for p in prods if p.abaixo_minimo)],
                   ['Valor em estoque', moeda(sum(p.valor_estoque for p in prods))]]
    if secao('Enfermagem', 'escala'):
        from escala.models import Alocacao
        al = Alocacao.objects.filter(escala__clinica=c, data__range=(ini, fim), turno__isnull=False)
        linhas += [['Plantões escalados', al.filter(falta=False).count()],
                   ['Faltas em plantão', al.filter(falta=True).count()]]
    if secao('Locação de salas', 'agenda'):
        from locacao.models import Locacao
        lc = Locacao.objects.filter(clinica=c, inicio__gte=ini_dt, inicio__lt=fim_dt).exclude(
            status__in=('cancelada', 'recusada'))
        linhas += [['Locações', lc.count()], ['Valor das locações', moeda(lc.aggregate(s=Sum('valor'))['s'] or 0)]]
    if secao('Relacionamento', 'callcenter'):
        from agenda.models import AvaliacaoNPS
        notas = list(AvaliacaoNPS.objects.filter(clinica=c, criado_em__gte=ini_dt, criado_em__lt=fim_dt)
                     .values_list('nota', flat=True))
        nps = round((sum(1 for n in notas if n >= 9) - sum(1 for n in notas if n <= 6)) * 100 / len(notas)) if notas else '-'
        linhas += [['Respostas da pesquisa de satisfação', len(notas)], ['NPS', nps]]
    if secao('Ouvidoria', 'ouvidoria'):
        from ouvidoria.models import Manifestacao
        ms = Manifestacao.objects.filter(clinica=c, criado_em__gte=ini_dt, criado_em__lt=fim_dt)
        linhas += [['Manifestações recebidas', ms.count()],
                   ['  Reclamações', ms.filter(tipo='reclamacao').count()],
                   ['  Elogios', ms.filter(tipo='elogio').count()]]
    return ['Indicador', 'Valor'], linhas, None


GERADORES = {
    'visao_geral': visao_geral,
    'internacoes': internacoes,
    'indicadores_hospitalares': indicadores_hospitalares,
    'dispensacoes': dispensacoes,
    'medicamentos_dispensados': medicamentos_dispensados,
    'controlados': controlados,
    'horas_enfermagem': horas_enfermagem,
    'faltas_enfermagem': faltas_enfermagem,
    'guias_tiss': guias_tiss,
    'glosas': glosas,
    'locacoes': locacoes,
    'diagnosticos': diagnosticos,
    'documentos_emitidos': documentos_emitidos,
    'autorizacoes_pagamento': autorizacoes_pagamento,
}
