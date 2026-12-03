from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Medicamento, Medico, Paciente
from contas.models import Clinica, Perfil, Usuario, Vinculo
from documentos.models import Documento, ItemPrescricao
from estoque.models import MovimentoEstoque, Produto
from financeiro.models import Lancamento

from . import services
from .models import Devolucao, Dispensacao
from .services import ErroFarmacia

D = Decimal
HOJE = timezone.localdate()


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica Teste')
        farm = Perfil.objects.create(clinica=cls.clinica, nome='Farmácia',
                                     permissoes={'farmacia': 'editar', 'estoque': 'ver'})
        rec = Perfil.objects.create(clinica=cls.clinica, nome='Recepção', permissoes={'agenda': 'editar'})
        cls.u_farm = Usuario.objects.create_user('farm', password='x')
        cls.u_rec = Usuario.objects.create_user('rec', password='x')
        Vinculo.objects.create(usuario=cls.u_farm, clinica=cls.clinica, perfil=farm)
        Vinculo.objects.create(usuario=cls.u_rec, clinica=cls.clinica, perfil=rec)
        cls.medico = Medico.objects.create(clinica=cls.clinica, nome='Dr. Paulo', registro='1234', uf_registro='SP')
        cls.pac = Paciente.objects.create(clinica=cls.clinica, nome='Maria Souza', cpf='123.456.789-00',
                                          alergias='Dipirona')
        cls.med_amox = Medicamento.objects.create(clinica=cls.clinica, nome='Amoxicilina 500mg',
                                                  principio_ativo='AMOXICILINA')
        cls.med_clona = Medicamento.objects.create(clinica=cls.clinica, nome='Clonazepam 2mg',
                                                   principio_ativo='CLONAZEPAM', controlado=True)

    def setUp(self):
        self.amox = Produto.objects.create(clinica=self.clinica, nome='Amoxicilina 500mg cáps', categoria='medicamento',
                                           medicamento=self.med_amox, unidade='cáps', estoque_minimo=5)
        self.clona = Produto.objects.create(clinica=self.clinica, nome='Clonazepam 2mg comp', categoria='medicamento',
                                            medicamento=self.med_clona, unidade='comp')
        self.entrada(self.amox, 10, 'VENCIDO', HOJE - timedelta(days=5))
        self.entrada(self.amox, 10, 'L1', HOJE + timedelta(days=30))
        self.entrada(self.amox, 20, 'L2', HOJE + timedelta(days=200))
        self.entrada(self.clona, 30, 'C1', HOJE + timedelta(days=300))

    def entrada(self, prod, qtd, lote, validade, custo=D('1.00')):
        return MovimentoEstoque.objects.create(clinica=self.clinica, produto=prod, tipo='entrada', quantidade=qtd,
                                               lote=lote, validade=validade, custo_unitario=custo)

    def lotes(self, prod):
        prod.refresh_from_db()
        return {g['lote']: g['saldo'] for g in services.saldos_por_lote(self.clinica, [prod])[prod.pk]}

    def dispensar(self, itens, **kw):
        return services.dispensar(self.clinica, self.u_farm, self.pac, itens, **kw)

    def entrar(self, usuario):
        self.client.force_login(usuario)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()


class SaldoPorLoteTests(Base):
    def test_lotes_em_ordem_de_validade_e_vencido_marcado(self):
        lotes = services.saldos_por_lote(self.clinica, [self.amox])[self.amox.pk]
        self.assertEqual([g['lote'] for g in lotes], ['VENCIDO', 'L1', 'L2'])
        self.assertTrue(lotes[0]['vencido'])
        self.assertFalse(lotes[1]['vencido'])

    def test_saida_sem_lote_consome_lote_mais_antigo(self):
        MovimentoEstoque.objects.create(clinica=self.clinica, produto=self.amox, tipo='saida', quantidade=12)
        self.assertEqual(self.lotes(self.amox), {'L1': D('8'), 'L2': D('20')})

    def test_entrada_sem_lote_vira_grupo_sem_lote(self):
        MovimentoEstoque.objects.create(clinica=self.clinica, produto=self.amox, tipo='ajuste_mais', quantidade=3)
        self.assertEqual(self.lotes(self.amox)[''], D('3'))


class DispensacaoTests(Base):
    def test_fefo_ignora_vencido_e_divide_entre_lotes(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('15'), 'posologia': '1 cáps 8/8h'}])
        itens = list(disp.itens.order_by('id'))
        self.assertEqual([(i.lote, i.quantidade) for i in itens], [('L1', D('10')), ('L2', D('5'))])
        self.assertEqual(self.lotes(self.amox), {'VENCIDO': D('10'), 'L2': D('15')})
        self.amox.refresh_from_db()
        self.assertEqual(self.amox.saldo, D('25'))
        mov = itens[0].movimento
        self.assertEqual((mov.tipo, mov.paciente, mov.lote), ('dispensacao', self.pac, 'L1'))
        self.assertEqual(disp.numero, 1)
        self.assertEqual(self.dispensar([{'produto': self.amox, 'quantidade': D('1')}]).numero, 2)

    def test_saldo_insuficiente_fora_de_vencidos(self):
        with self.assertRaisesMessage(ErroFarmacia, 'Saldo insuficiente'):
            self.dispensar([{'produto': self.amox, 'quantidade': D('31')}])
        self.assertFalse(Dispensacao.objects.exists())

    def test_lote_vencido_escolhido_e_recusado(self):
        with self.assertRaisesMessage(ErroFarmacia, 'vencido'):
            self.dispensar([{'produto': self.amox, 'quantidade': D('1'), 'lote': 'VENCIDO'}])

    def test_lote_escolhido(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('2'), 'lote': 'L2'}])
        self.assertEqual(disp.itens.get().lote, 'L2')

    def test_mesmo_produto_em_duas_linhas_respeita_saldo(self):
        with self.assertRaises(ErroFarmacia):
            self.dispensar([{'produto': self.amox, 'quantidade': D('20')},
                            {'produto': self.amox, 'quantidade': D('15')}])

    def test_controlado_exige_receita_e_prescritor(self):
        item = [{'produto': self.clona, 'quantidade': D('30')}]
        with self.assertRaisesMessage(ErroFarmacia, 'nº da receita'):
            self.dispensar(item)
        with self.assertRaisesMessage(ErroFarmacia, 'prescritor'):
            self.dispensar(item, receita_numero='SP-123')
        disp = self.dispensar(item, receita_numero='SP-123', medico=self.medico)
        self.assertTrue(disp.tem_controlado)
        self.assertEqual(disp.documento_retirada, '123.456.789-00')

    def test_cobranca_gera_conta_a_receber(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('4'), 'valor_unitario': D('2.50')}],
                              cobrar=True)
        self.assertEqual(disp.valor_total, D('10.00'))
        self.assertEqual((disp.lancamento.tipo, disp.lancamento.paciente, disp.lancamento.valor),
                         ('receita', self.pac, D('10.00')))

    def test_alerta_estoque_minimo(self):
        from contas.models import Lembrete
        Produto.objects.filter(pk=self.amox.pk).update(estoque_minimo=15)
        self.dispensar([{'produto': self.amox, 'quantidade': D('26')}])
        self.assertTrue(Lembrete.objects.filter(clinica=self.clinica, origem='estoque_min').exists())


class DevolucaoEstornoTests(Base):
    def test_devolucao_volta_ao_mesmo_lote(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('6')}])
        item = disp.itens.get()
        services.devolver(item, D('2'), 'estoque', self.u_farm, 'sobra')
        self.assertEqual(self.lotes(self.amox)['L1'], D('6'))
        item.refresh_from_db()
        self.assertEqual(item.devolvido, D('2'))
        with self.assertRaisesMessage(ErroFarmacia, 'no máximo 4'):
            services.devolver(item, D('5'), 'estoque', self.u_farm)

    def test_descarte_nao_altera_estoque(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('6')}])
        services.devolver(disp.itens.get(), D('6'), 'descarte', self.u_farm)
        self.amox.refresh_from_db()
        self.assertEqual(self.amox.saldo, D('34'))
        self.assertIsNone(Devolucao.objects.get().movimento)

    def test_estorno_devolve_estoque_e_cancela_cobranca(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('15'), 'valor_unitario': D('1')}], cobrar=True)
        services.estornar(disp, self.u_farm, 'lançado no paciente errado')
        self.amox.refresh_from_db()
        self.assertEqual(self.amox.saldo, D('40'))
        self.assertEqual(Lancamento.objects.get(pk=disp.lancamento_id).status, 'cancelado')
        self.assertFalse(MovimentoEstoque.objects.filter(tipo='dispensacao').exists())
        with self.assertRaises(ErroFarmacia):
            services.estornar(disp, self.u_farm, 'de novo')

    def test_estorno_bloqueado_com_devolucao(self):
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('2')}])
        services.devolver(disp.itens.get(), D('1'), 'estoque', self.u_farm)
        with self.assertRaisesMessage(ErroFarmacia, 'devoluções'):
            services.estornar(disp, self.u_farm, 'erro')


class ReceitaControladosTests(Base):
    def receita(self):
        doc = Documento.objects.create(clinica=self.clinica, tipo='receita_especial', paciente=self.pac,
                                       medico=self.medico)
        ItemPrescricao.objects.create(documento=doc, medicamento=self.med_clona, quantidade='30 comprimidos',
                                      posologia='1 comp à noite')
        return doc

    def test_receita_pendente_e_sugestao(self):
        doc = self.receita()
        self.assertIn(doc, services.receitas_pendentes(self.clinica))
        sug = services.itens_da_receita(self.clinica, doc)
        self.assertEqual((sug[0]['produto'], sug[0]['quantidade']), (self.clona, D('30')))
        self.dispensar([{'produto': self.clona, 'quantidade': D('30'), 'item_prescricao': doc.itens.get()}],
                       prescricao=doc)
        self.assertNotIn(doc, services.receitas_pendentes(self.clinica))

    def test_livro_de_controlados(self):
        doc = self.receita()
        self.dispensar([{'produto': self.clona, 'quantidade': D('10')}], prescricao=doc)
        livro = services.livro_controlados(self.clinica, HOJE.replace(day=1), HOJE)
        self.assertEqual(len(livro), 1)
        b = livro[0]
        self.assertEqual((b['entradas'], b['saidas'], b['saldo_final']), (D('30'), D('10'), D('20')))
        self.assertEqual(b['linhas'][-1]['disp'].medico, self.medico)


class ViewsTests(Base):
    def test_sem_permissao(self):
        self.entrar(self.u_rec)
        self.assertEqual(self.client.get(reverse('farmacia:painel')).status_code, 403)

    def test_paginas_abrem(self):
        self.entrar(self.u_farm)
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('3')}])
        services.devolver(disp.itens.get(), D('1'), 'estoque', self.u_farm)
        for nome, args in [('painel', []), ('dispensar', []), ('detalhe', [disp.pk]), ('comprovante', [disp.pk]),
                           ('entrada', []), ('estoque', []), ('paciente', [self.pac.pk]), ('movimentacao', []),
                           ('controlados', [])]:
            r = self.client.get(reverse(f'farmacia:{nome}', args=args))
            self.assertEqual(r.status_code, 200, nome)
        r = self.client.get(reverse('farmacia:dispensar') + f'?paciente={self.pac.pk}')
        self.assertContains(r, 'Dipirona')

    def test_dispensar_pela_tela_com_receita(self):
        self.entrar(self.u_farm)
        doc = Documento.objects.create(clinica=self.clinica, tipo='receita', paciente=self.pac, medico=self.medico)
        ip = ItemPrescricao.objects.create(documento=doc, medicamento=self.med_amox, quantidade='21 cápsulas',
                                           posologia='1 cáps 8/8h por 7 dias')
        r = self.client.get(reverse('farmacia:dispensar') + f'?receita={doc.pk}')
        self.assertContains(r, '1 cáps 8/8h por 7 dias')
        r = self.client.post(reverse('farmacia:dispensar'), {
            'prescricao': doc.pk, 'paciente': self.pac.pk, 'finalidade': 'entrega',
            'data': timezone.localtime().strftime('%Y-%m-%dT%H:%M'), 'n_linhas': 2,
            'produto_0': self.amox.pk, 'lote_0': '__auto__', 'quantidade_0': '21', 'posologia_0': 'x',
            'item_prescricao_0': ip.pk, 'valor_0': '', 'produto_1': '', 'lote_1': '__auto__'})
        disp = Dispensacao.objects.get()
        self.assertRedirects(r, reverse('farmacia:detalhe', args=[disp.pk]))
        self.assertEqual((disp.prescricao, disp.medico), (doc, self.medico))
        self.assertEqual(sum(i.quantidade for i in disp.itens.all()), D('21'))
        self.assertEqual(disp.itens.first().item_prescricao, ip)

    def test_dispensar_erro_mantem_tela(self):
        self.entrar(self.u_farm)
        r = self.client.post(reverse('farmacia:dispensar'), {
            'paciente': self.pac.pk, 'finalidade': 'entrega', 'data': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
            'n_linhas': 1, 'produto_0': self.amox.pk, 'lote_0': '__auto__', 'quantidade_0': '999'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Saldo insuficiente')

    def test_entrada_exige_lote_e_validade(self):
        self.entrar(self.u_farm)
        url = reverse('farmacia:entrada')
        r = self.client.post(url, {'produto': self.amox.pk, 'quantidade': '5', 'custo_unitario': '1',
                                   'data': HOJE.isoformat()})
        self.assertEqual(r.status_code, 200)
        r = self.client.post(url, {'produto': self.amox.pk, 'quantidade': '5', 'custo_unitario': '2,00',
                                   'data': HOJE.isoformat(), 'lote': 'L9',
                                   'validade': (HOJE + timedelta(days=90)).isoformat()})
        self.assertRedirects(r, reverse('farmacia:estoque'))
        self.assertEqual(self.lotes(self.amox)['L9'], D('5'))

    def test_devolver_e_estornar_pela_tela(self):
        self.entrar(self.u_farm)
        disp = self.dispensar([{'produto': self.amox, 'quantidade': D('4')}])
        item = disp.itens.get()
        self.client.post(reverse('farmacia:devolver', args=[disp.pk]),
                         {f'dev_{item.pk}': '1', 'destino': 'estoque', 'motivo': 'sobra'})
        item.refresh_from_db()
        self.assertEqual(item.devolvido, D('1'))
        disp2 = self.dispensar([{'produto': self.amox, 'quantidade': D('2')}])
        self.client.post(reverse('farmacia:estornar', args=[disp2.pk]), {'motivo': 'engano'})
        disp2.refresh_from_db()
        self.assertTrue(disp2.estornada)
