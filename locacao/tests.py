from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from agenda.forms import AgendamentoForm
from agenda.models import Agendamento, Recurso
from cadastros.models import Especialidade, Medico, Paciente, TipoAtendimento
from contas.models import Clinica, Lembrete, Perfil, Usuario, Vinculo
from estoque.models import Produto
from financeiro.models import Lancamento

from . import services
from .models import ItemComposicao, Locacao
from .services import ErroLocacao


def amanha(h, m=0, dias=1):
    d = timezone.localdate() + timedelta(days=dias)
    return timezone.make_aware(datetime.combine(d, datetime.min.time()).replace(hour=h, minute=m))


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica Teste')
        recep = Perfil.objects.create(clinica=cls.clinica, nome='Recepção', permissoes={'agenda': 'editar'})
        med = Perfil.objects.create(clinica=cls.clinica, nome='Médico', permissoes={'agenda': 'ver'})
        cls.u_rec = Usuario.objects.create_user('recep', password='x')
        cls.u_med = Usuario.objects.create_user('dra', password='x')
        Vinculo.objects.create(usuario=cls.u_rec, clinica=cls.clinica, perfil=recep)
        Vinculo.objects.create(usuario=cls.u_med, clinica=cls.clinica, perfil=med)
        cls.derma = Especialidade.objects.create(clinica=cls.clinica, nome='Dermatologia')
        cls.ana = Medico.objects.create(clinica=cls.clinica, nome='Dra. Ana', usuario=cls.u_med,
                                        celular='11999990000', percentual_repasse=50)
        cls.bruno = Medico.objects.create(clinica=cls.clinica, nome='Dr. Bruno')
        cls.sala = Recurso.objects.create(
            clinica=cls.clinica, nome='Sala 3', tipo='sala', composicao='procedimento', aluguel=True,
            valor_hora=Decimal('50'), valor_periodo=Decimal('180'), horas_periodo=4, valor_diaria=Decimal('400'),
            cancelamento_horas=24, multa_cancelamento=Decimal('50'))
        cls.bisturi = Recurso.objects.create(clinica=cls.clinica, nome='Bisturi elétrico', tipo='equipamento',
                                             aluguel=True, valor_hora=Decimal('20'))
        cls.luvas = Produto.objects.create(clinica=cls.clinica, nome='Luva estéril', categoria='material')
        ItemComposicao.objects.create(clinica=cls.clinica, recurso=cls.sala, categoria='equipamento',
                                      descricao='Foco cirúrgico')
        ItemComposicao.objects.create(clinica=cls.clinica, recurso=cls.sala, categoria='material',
                                      descricao='Luvas estéreis', quantidade=4, produto=cls.luvas,
                                      quantidade_inclusa=2, conferir_devolucao=False)
        cls.tipo = TipoAtendimento.objects.create(clinica=cls.clinica, nome='Consulta', duracao_minutos=30)
        cls.paciente = Paciente.objects.create(clinica=cls.clinica, nome='Carlos')

    def entrar(self, usuario):
        self.client.force_login(usuario)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def reservar(self, ini=None, fim=None, medico=None, confirmar=True, equipamentos=(), app=False, **kw):
        loc = Locacao(clinica=self.clinica, recurso=kw.pop('recurso', self.sala), medico=medico or self.ana,
                      inicio=ini or amanha(8), fim=fim or amanha(12), modalidade=kw.pop('modalidade', 'hora'), **kw)
        return services.salvar(loc, list(equipamentos), self.u_rec, confirmar_agora=confirmar, app=app)


@mock.patch('notificacoes.services._despachar', lambda ids: None)
class LocacaoTests(Base):
    # ------------------------------------------------------------------ preço
    def test_preco_por_hora_periodo_e_diaria(self):
        s = self.sala
        self.assertEqual(services.calcular_valor(s, 'hora', amanha(8), amanha(9, 30)), Decimal('75.00'))
        self.assertEqual(services.calcular_valor(s, 'periodo', amanha(8), amanha(12)), Decimal('180.00'))
        self.assertEqual(services.calcular_valor(s, 'periodo', amanha(8), amanha(13)), Decimal('360.00'))
        self.assertEqual(services.calcular_valor(s, 'dia', amanha(8), amanha(18, dias=2)), Decimal('800.00'))
        with self.assertRaises(ErroLocacao):
            services.calcular_valor(self.bisturi, 'dia', amanha(8), amanha(9))

    def test_equipamento_adicional_soma_e_desconto(self):
        loc = self.reservar(equipamentos=[self.bisturi], desconto=Decimal('30'))
        self.assertEqual((loc.valor_sala, loc.valor_equipamentos, loc.valor),
                         (Decimal('200.00'), Decimal('80.00'), Decimal('250.00')))

    # ------------------------------------------------------------------ autorização e conflitos
    def test_autorizacao_por_profissional_ou_especialidade(self):
        self.sala.medicos_autorizados.add(self.bruno)
        self.assertFalse(self.sala.autorizado(self.ana))
        with self.assertRaisesMessage(ErroLocacao, 'não está autorizado'):
            self.reservar()
        self.sala.especialidades_autorizadas.add(self.derma)
        self.ana.especialidades.add(self.derma)
        self.assertTrue(self.sala.autorizado(self.ana))

    def test_sala_nao_alugavel(self):
        sala = Recurso.objects.create(clinica=self.clinica, nome='Consultório 1', valor_hora=10)
        with self.assertRaisesMessage(ErroLocacao, 'não está disponível para aluguel'):
            self.reservar(recurso=sala)

    def test_conflito_com_outra_locacao_e_intervalo_de_preparo(self):
        self.reservar()
        with self.assertRaisesMessage(ErroLocacao, 'já está reservado'):
            self.reservar(amanha(11), amanha(13), medico=self.bruno)
        self.reservar(amanha(12), amanha(14), medico=self.bruno)  # encosta: permitido sem intervalo
        self.sala.intervalo_minutos = 30
        self.sala.save()
        with self.assertRaisesMessage(ErroLocacao, 'intervalo'):
            self.reservar(amanha(14, 15), amanha(15), medico=self.ana)

    def test_equipamento_adicional_tambem_fica_ocupado(self):
        self.reservar(equipamentos=[self.bisturi])
        with self.assertRaisesMessage(ErroLocacao, 'Bisturi'):
            self.reservar(amanha(9), amanha(10), medico=self.bruno, recurso=self.bisturi)

    def test_cancelada_libera_horario(self):
        loc = self.reservar()
        services.cancelar(loc, self.u_rec)
        self.reservar(medico=self.bruno)

    def test_agenda_de_paciente_respeita_aluguel(self):
        self.reservar()
        dados = {'paciente': self.paciente.pk, 'tipo': self.tipo.pk, 'inicio': amanha(9).strftime('%Y-%m-%dT%H:%M'),
                 'recurso': self.sala.pk, 'status': 'agendado', 'autorizacao_status': 'nao_requer'}
        outro = AgendamentoForm({**dados, 'medico': self.bruno.pk}, clinica=self.clinica)
        self.assertFalse(outro.is_valid())
        self.assertIn('alugado', str(outro.errors['recurso']))
        locatario = AgendamentoForm({**dados, 'medico': self.ana.pk}, clinica=self.clinica)
        self.assertTrue(locatario.is_valid(), locatario.errors)

    def test_agendamento_de_outro_bloqueia_locacao(self):
        Agendamento.objects.create(clinica=self.clinica, paciente=self.paciente, medico=self.bruno, tipo=self.tipo,
                                   inicio=amanha(9), recurso=self.sala, notificar=False)
        with self.assertRaisesMessage(ErroLocacao, 'atendimento de Dr. Bruno'):
            self.reservar()

    # ------------------------------------------------------------------ confirmação, financeiro, checklist
    def test_confirmacao_gera_conta_a_receber_e_checklist(self):
        loc = self.reservar()
        self.assertEqual(loc.status, 'confirmada')
        lan = Lancamento.objects.get(locacao=loc)
        self.assertEqual((lan.tipo, lan.valor, lan.medico, lan.status, lan.vencimento),
                         ('receita', Decimal('200.00'), self.ana, 'pendente', amanha(8).date()))
        preparo = list(loc.checklist.filter(fase='preparo').values_list('descricao', flat=True))
        self.assertEqual(preparo, [services.PREPARO_PADRAO, 'Foco cirúrgico', 'Luvas estéreis'])
        devol = list(loc.checklist.filter(fase='devolucao').values_list('descricao', flat=True))
        self.assertEqual(devol, [services.DEVOLUCAO_PADRAO, 'Foco cirúrgico'])
        self.assertTrue(loc.checklist.get(descricao='Luvas estéreis').estoque_insuficiente)

    def test_solicitacao_nao_gera_financeiro_ate_confirmar(self):
        loc = self.reservar(confirmar=False)
        self.assertEqual(loc.status, 'solicitada')
        self.assertFalse(Lancamento.objects.filter(locacao=loc).exists())
        self.assertFalse(loc.checklist.exists())
        services.confirmar(loc, self.u_rec)
        self.assertTrue(Lancamento.objects.filter(locacao=loc).exists())

    def test_aluguel_nao_entra_no_repasse(self):
        from painel.relatorios import _repasse
        loc = self.reservar()
        lan = loc.lancamento
        lan.status = 'pago'
        lan.save()
        hoje = timezone.localdate()
        _, linhas, _ = _repasse(self.clinica, hoje - timedelta(days=5), hoje + timedelta(days=5), None)
        self.assertEqual(linhas, [])

    def test_edicao_atualiza_lancamento_pendente_e_bloqueia_se_pago(self):
        loc = self.reservar()
        loc.fim = amanha(10)
        services.salvar(loc, None, self.u_rec)
        self.assertEqual(loc.lancamento.valor, Decimal('100.00'))
        Lancamento.objects.filter(locacao=loc).update(status='pago')
        loc.fim = amanha(12)
        with self.assertRaisesMessage(ErroLocacao, 'já foi recebido'):
            services.salvar(loc, None, self.u_rec)

    def test_entrega_exige_checklist_e_devolucao(self):
        loc = self.reservar()
        with self.assertRaisesMessage(ErroLocacao, 'checklist de preparo'):
            services.entregar(loc)
        for item in loc.checklist.filter(fase='preparo'):
            services.marcar_item(item, 'ok', self.u_rec)
        loc.refresh_from_db()
        self.assertIsNotNone(loc.preparo_ok_em)
        services.entregar(loc)
        with self.assertRaisesMessage(ErroLocacao, 'devolução'):
            services.devolver(loc)
        itens = list(loc.checklist.filter(fase='devolucao'))
        with self.assertRaisesMessage(ErroLocacao, 'Descreva'):
            services.marcar_item(itens[1], 'problema', self.u_rec)
        services.marcar_item(itens[0], 'ok', self.u_rec)
        services.marcar_item(itens[1], 'problema', self.u_rec, 'Lâmpada queimada')
        with self.assertRaisesMessage(ErroLocacao, 'materiais consumidos'):
            services.devolver(loc)
        services.registrar_consumo(loc, [], self.u_rec)  # nenhum material consumido
        services.devolver(loc)
        self.assertEqual(loc.status, 'concluida')
        self.assertTrue(Lembrete.objects.filter(clinica=self.clinica, origem='locacao',
                                                mensagem__contains='Lâmpada').exists())

    # ------------------------------------------------------------------ cancelamento
    def test_cancelamento_no_prazo_cancela_cobranca(self):
        loc = self.reservar(amanha(8, dias=3), amanha(12, dias=3))
        services.cancelar(loc, self.u_rec, 'Mudou a data')
        self.assertEqual(loc.multa, 0)
        self.assertEqual(Lancamento.objects.get(locacao=loc).status, 'cancelado')

    def test_cancelamento_tardio_vira_multa(self):
        ini = timezone.now() + timedelta(hours=5)
        loc = self.reservar(ini, ini + timedelta(hours=2))
        aviso = services.cancelar(loc, self.u_rec)
        self.assertEqual(loc.multa, Decimal('50.00'))
        lan = Lancamento.objects.get(locacao=loc)
        self.assertEqual((lan.status, lan.valor), ('pendente', Decimal('50.00')))
        self.assertIn('Multa', aviso)

    # ------------------------------------------------------------------ telas da recepção
    def test_telas_da_recepcao(self):
        self.entrar(self.u_rec)
        loc = self.reservar()
        for url in (reverse('locacao:painel'), reverse('locacao:painel') + '?aba=hoje', reverse('locacao:mapa'),
                    reverse('locacao:nova'), reverse('locacao:detalhe', args=[loc.pk]),
                    reverse('locacao:editar', args=[loc.pk]), reverse('locacao:composicao', args=[self.sala.pk]),
                    reverse('agenda:recurso_list'), reverse('agenda:recurso_editar', args=[self.sala.pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_nova_pela_recepcao_e_checklist_pela_tela(self):
        self.entrar(self.u_rec)
        r = self.client.post(reverse('locacao:nova'), {
            'recurso': self.sala.pk, 'medico': self.ana.pk, 'inicio': amanha(13).strftime('%Y-%m-%dT%H:%M'),
            'fim': amanha(17).strftime('%Y-%m-%dT%H:%M'), 'modalidade': 'periodo', 'desconto': '0',
            'equipamentos': [self.bisturi.pk], 'confirmar_agora': 'on'})
        loc = Locacao.objects.get()
        self.assertRedirects(r, reverse('locacao:detalhe', args=[loc.pk]))
        self.assertEqual((loc.status, loc.valor), ('confirmada', Decimal('260.00')))
        ids = list(loc.checklist.filter(fase='preparo').values_list('pk', flat=True))
        self.client.post(reverse('locacao:checklist', args=[loc.pk]), {'item': ids, 'situacao': 'ok'})
        self.client.post(reverse('locacao:acao', args=[loc.pk, 'entregar']))
        loc.refresh_from_db()
        self.assertEqual(loc.status, 'em_uso')

    def test_preco_ajax(self):
        self.entrar(self.u_rec)
        r = self.client.get(reverse('locacao:preco'), {'recurso': self.sala.pk, 'modalidade': 'hora',
                                                       'inicio': amanha(8).strftime('%Y-%m-%dT%H:%M'),
                                                       'fim': amanha(10).strftime('%Y-%m-%dT%H:%M'),
                                                       'eq': [self.bisturi.pk], 'desconto': '10,00'})
        self.assertEqual(r.json()['total'], 'R$ 130,00')

    def test_composicao_salva_itens(self):
        self.entrar(self.u_rec)
        url = reverse('locacao:composicao', args=[self.bisturi.pk])
        r = self.client.post(url, {
            'composicao_itens-TOTAL_FORMS': '1', 'composicao_itens-INITIAL_FORMS': '0',
            'composicao_itens-0-categoria': 'equipamento', 'composicao_itens-0-descricao': 'Caneta e placa',
            'composicao_itens-0-quantidade': '1', 'composicao_itens-0-ordem': '0',
            'composicao_itens-0-quantidade_inclusa': '0',
            'composicao_itens-0-conferir_devolucao': 'on'})
        self.assertRedirects(r, url)
        self.assertEqual(self.bisturi.composicao_itens.get().clinica, self.clinica)

    # ------------------------------------------------------------------ app do médico
    def test_app_medico_solicita_e_recepcao_e_alertada(self):
        self.entrar(self.u_med)
        self.assertContains(self.client.get(reverse('areamedica:salas')), 'Sala 3')
        self.assertEqual(self.client.get(reverse('areamedica:sala', args=[self.sala.pk])).status_code, 200)
        r = self.client.post(reverse('areamedica:sala', args=[self.sala.pk]), {
            'data': amanha(8).date().isoformat(), 'hora_inicio': '08:00', 'hora_fim': '10:00', 'modalidade': 'hora',
            'equipamentos': [self.bisturi.pk], 'finalidade': 'Exérese de nevo'})
        self.assertRedirects(r, reverse('areamedica:locacoes'))
        loc = Locacao.objects.get()
        self.assertEqual((loc.status, loc.origem, loc.valor), ('solicitada', 'app_medico', Decimal('140.00')))
        self.assertTrue(Lembrete.objects.filter(origem='locacao', titulo__contains='solicitado').exists())
        self.assertContains(self.client.get(reverse('areamedica:locacoes')), 'Solicitada')

    def test_app_aprovacao_automatica_confirma(self):
        self.sala.aprovacao_automatica = True
        self.sala.save()
        loc = self.reservar(confirmar=False, app=True)
        self.assertEqual(loc.status, 'confirmada')
        self.assertTrue(loc.lancamentos.exists())

    def test_app_nao_mostra_sala_sem_autorizacao_nem_nome_de_outro_locatario(self):
        self.reservar(medico=self.bruno)
        self.entrar(self.u_med)
        r = self.client.get(reverse('areamedica:sala', args=[self.sala.pk]) + f'?data={amanha(8).date()}')
        self.assertContains(r, 'Ocupado')
        self.assertNotContains(r, 'Dr. Bruno')
        self.sala.medicos_autorizados.add(self.bruno)
        self.assertEqual(self.client.get(reverse('areamedica:sala', args=[self.sala.pk])).status_code, 403)

    def test_app_medico_cancela_a_propria_reserva(self):
        loc = self.reservar(amanha(8, dias=3), amanha(12, dias=3))
        outra = self.reservar(amanha(8, dias=3), amanha(12, dias=3), medico=self.bruno, recurso=self.bisturi)
        self.entrar(self.u_med)
        self.client.post(reverse('areamedica:locacao_cancelar', args=[loc.pk]))
        loc.refresh_from_db()
        self.assertEqual(loc.status, 'cancelada')
        self.assertEqual(self.client.post(reverse('areamedica:locacao_cancelar', args=[outra.pk])).status_code, 404)


@mock.patch('notificacoes.services._despachar', lambda ids: None)
class ConsumoMaterialTests(Base):
    """Luvas: custo 2,00, 2 inclusas no aluguel. Gaze: preço próprio de 1,50."""

    def setUp(self):
        from estoque.models import MovimentoEstoque
        MovimentoEstoque.objects.create(clinica=self.clinica, produto=self.luvas, tipo='entrada', quantidade=10,
                                        custo_unitario=Decimal('2.00'))
        self.gaze = Produto.objects.create(clinica=self.clinica, nome='Gaze', preco_cobranca=Decimal('1.50'))
        self.loc = self.reservar()
        for item in self.loc.checklist.filter(fase='preparo'):
            services.marcar_item(item, 'ok', self.u_rec)
        services.entregar(self.loc)

    def test_franquia_preco_e_baixa_no_estoque(self):
        self.sala.acrescimo_materiais = Decimal('50')
        self.sala.save()
        self.loc.refresh_from_db()
        services.registrar_consumo(self.loc, [(self.luvas, 5), (self.gaze, 4)], self.u_rec)
        luvas = self.loc.consumos.get(produto=self.luvas)
        self.assertEqual((luvas.inclusa, luvas.valor_unitario, luvas.valor),
                         (Decimal('2'), Decimal('3.00'), Decimal('9.00')))  # custo 2,00 + 50%; 3 cobradas
        self.assertEqual(self.loc.consumos.get(produto=self.gaze).valor, Decimal('6.00'))  # preço próprio
        self.luvas.refresh_from_db()
        self.assertEqual(self.luvas.saldo, Decimal('5'))
        self.loc.refresh_from_db()
        lan = self.loc.lancamento_materiais
        self.assertEqual((lan.valor, lan.medico, lan.locacao, lan.status),
                         (Decimal('15.00'), self.ana, self.loc, 'pendente'))
        self.assertNotEqual(self.loc.lancamento.pk, lan.pk)  # aluguel e materiais em contas separadas
        self.assertEqual(self.loc.lancamento.valor, Decimal('200.00'))

    def test_franquia_vale_para_a_soma_dos_registros(self):
        services.registrar_consumo(self.loc, [(self.luvas, 1)], self.u_rec)
        services.registrar_consumo(self.loc, [(self.luvas, 3)], self.u_rec)
        self.assertEqual([c.inclusa for c in self.loc.consumos.all()], [Decimal('1'), Decimal('1')])
        self.assertEqual(self.loc.valor_materiais, Decimal('4.00'))

    def test_remover_devolve_estoque_e_redistribui_franquia(self):
        services.registrar_consumo(self.loc, [(self.luvas, 2)], self.u_rec)
        services.registrar_consumo(self.loc, [(self.luvas, 3)], self.u_rec)
        services.remover_consumo(self.loc.consumos.order_by('id').first())
        restante = self.loc.consumos.get()
        self.assertEqual((restante.inclusa, restante.valor), (Decimal('2'), Decimal('2.00')))
        self.luvas.refresh_from_db()
        self.assertEqual(self.luvas.saldo, Decimal('7'))
        services.remover_consumo(restante)
        self.loc.refresh_from_db()
        self.assertEqual(self.loc.lancamento_materiais.status, 'cancelado')

    def test_so_franquia_nao_gera_cobranca(self):
        services.registrar_consumo(self.loc, [(self.luvas, 2)], self.u_rec)
        self.loc.refresh_from_db()
        self.assertIsNone(self.loc.lancamento_materiais)
        self.assertIsNotNone(self.loc.consumo_registrado_em)

    def test_materiais_pagos_nao_podem_mudar(self):
        services.registrar_consumo(self.loc, [(self.gaze, 2)], self.u_rec)
        self.loc.refresh_from_db()
        Lancamento.objects.filter(pk=self.loc.lancamento_materiais_id).update(status='pago')
        self.loc.refresh_from_db()
        with self.assertRaisesMessage(ErroLocacao, 'já foram recebidos'):
            services.registrar_consumo(self.loc, [(self.gaze, 1)], self.u_rec)

    def test_consumo_so_com_sala_em_uso_ou_concluida(self):
        outra = self.reservar(amanha(14), amanha(15))
        with self.assertRaisesMessage(ErroLocacao, 'sala em uso'):
            services.registrar_consumo(outra, [(self.gaze, 1)], self.u_rec)

    def test_estoque_negativo_avisa(self):
        avisos = services.registrar_consumo(self.loc, [(self.gaze, 3)], self.u_rec)
        self.assertIn('negativo', avisos[0])

    def test_materiais_fora_do_repasse(self):
        from painel.relatorios import _repasse
        services.registrar_consumo(self.loc, [(self.gaze, 2)], self.u_rec)
        Lancamento.objects.filter(locacao=self.loc).update(status='pago', data_pagamento=timezone.localdate())
        hoje = timezone.localdate()
        self.assertEqual(_repasse(self.clinica, hoje - timedelta(days=5), hoje + timedelta(days=5), None)[1], [])

    def test_tela_registra_e_remove(self):
        self.entrar(self.u_rec)
        url = reverse('locacao:detalhe', args=[self.loc.pk])
        self.assertContains(self.client.get(url), 'Materiais consumidos')
        self.client.post(reverse('locacao:consumo', args=[self.loc.pk]),
                         {f'prod_{self.luvas.pk}': '3', 'produto_extra': self.gaze.pk, 'qtd_extra': '1,5'})
        self.assertEqual(self.loc.valor_materiais, Decimal('4.25'))  # 1 luva (2,00) + 1,5 gaze (1,50)
        c = self.loc.consumos.get(produto=self.gaze)
        self.client.post(reverse('locacao:consumo_remover', args=[self.loc.pk, c.pk]))
        self.assertFalse(self.loc.consumos.filter(produto=self.gaze).exists())
        self.assertContains(self.client.get(url), 'Total de materiais')

    def test_tela_nenhum_material_libera_devolucao(self):
        self.entrar(self.u_rec)
        self.client.post(reverse('locacao:consumo', args=[self.loc.pk]),
                         {f'prod_{self.luvas.pk}': '9', 'nenhum': '1'})
        self.loc.refresh_from_db()
        self.assertFalse(self.loc.consumos.exists())
        self.assertIsNotNone(self.loc.consumo_registrado_em)

    def test_app_medico_ve_materiais(self):
        services.registrar_consumo(self.loc, [(self.gaze, 2)], self.u_rec)
        self.entrar(self.u_med)
        self.assertContains(self.client.get(reverse('areamedica:locacoes')), 'Gaze')
