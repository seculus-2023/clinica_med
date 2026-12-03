from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Cid, Medicamento, Medico, Paciente
from contas.models import Clinica, Perfil, Usuario, Vinculo
from convenios import tiss
from convenios.models import GuiaTISS, LoteTISS, Operadora
from estoque.models import MovimentoEstoque, Produto
from farmacia import internacao as fi
from farmacia import services as fs

from . import conta as cs
from . import prescricao as rx
from . import services as si
from .forms import criar_leitos
from .models import Internacao, Leito, PrecoHospitalar, Unidade
from .services import ErroInternacao

D = Decimal


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Hospital Central', cnes='1234567')
        fat = Perfil.objects.create(clinica=cls.clinica, nome='Faturamento',
                                    permissoes={'convenios': 'editar', 'internacao': 'ver'})
        enf = Perfil.objects.create(clinica=cls.clinica, nome='Enfermagem', permissoes={'internacao': 'editar'})
        farm = Perfil.objects.create(clinica=cls.clinica, nome='Farmácia', permissoes={'farmacia': 'editar'})
        cls.u_fat = Usuario.objects.create_user('fat', password='x')
        cls.u_enf = Usuario.objects.create_user('enf', password='x')
        cls.u_farm = Usuario.objects.create_user('farm', password='x')
        Vinculo.objects.create(usuario=cls.u_fat, clinica=cls.clinica, perfil=fat)
        Vinculo.objects.create(usuario=cls.u_enf, clinica=cls.clinica, perfil=enf)
        Vinculo.objects.create(usuario=cls.u_farm, clinica=cls.clinica, perfil=farm)
        cls.medico = Medico.objects.create(clinica=cls.clinica, nome='Dr. Paulo', registro='1234', uf_registro='SP')
        cls.pac = Paciente.objects.create(clinica=cls.clinica, nome='Maria Souza')
        cls.op = Operadora.objects.create(clinica=cls.clinica, nome='Saúde Mais', registro_ans='123456',
                                          codigo_prestador='999')
        cls.cid = Cid.objects.create(codigo='J18.9', nome='Pneumonia não especificada')
        enfermaria = Unidade.objects.create(clinica=cls.clinica, nome='Clínica médica')
        uti = Unidade.objects.create(clinica=cls.clinica, nome='UTI adulto', tipo='uti')
        criar_leitos(enfermaria, 2, '2', 'enfermaria')
        criar_leitos(uti, 2, 'U', 'uti')
        cls.m_cef = Medicamento.objects.create(clinica=cls.clinica, nome='Ceftriaxona 1g', principio_ativo='CEFTRIAXONA')
        P = PrecoHospitalar.objects.create
        P(clinica=cls.clinica, grupo='diaria', acomodacao='enfermaria', descricao='Diária de enfermaria',
          codigo='60000775', valor=D('300'))
        P(clinica=cls.clinica, grupo='diaria', acomodacao='uti', descricao='Diária de UTI adulto',
          codigo='60000589', valor=D('1500'))
        P(clinica=cls.clinica, grupo='diaria', acomodacao='uti', descricao='Diária de UTI (Saúde Mais)',
          codigo='60000589', valor=D('1200'), operadora=cls.op)

    def setUp(self):
        self.cef = Produto.objects.create(clinica=self.clinica, nome='Ceftriaxona 1g frasco-ampola',
                                          categoria='medicamento', medicamento=self.m_cef, unidade='fr')
        MovimentoEstoque.objects.create(clinica=self.clinica, produto=self.cef, tipo='entrada', quantidade=20,
                                        lote='C1', validade=timezone.localdate() + timedelta(days=200),
                                        custo_unitario=D('12.50'))
        self.cef.refresh_from_db()

    def internar(self, convenio=True, dias=3):
        agora = timezone.now()
        i = Internacao(clinica=self.clinica, paciente=self.pac, medico=self.medico, motivo='Pneumonia grave',
                       data_admissao=agora - timedelta(days=dias), cid=self.cid,
                       operadora=self.op if convenio else None, carteirinha='0001' if convenio else '',
                       senha_autorizacao='S123', guia_operadora='G-77')
        return si.internar(i, Leito.objects.get(codigo='2-01'), self.u_enf)

    def entrar(self, u):
        self.client.force_login(u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()


class ContaTests(Base):
    def test_diarias_por_acomodacao_com_preco_do_convenio(self):
        i = self.internar()
        agora = timezone.now()
        si.transferir(i, Leito.objects.get(codigo='U-01'), self.u_enf, 'Piora', agora - timedelta(days=1))
        si.dar_alta(i, 'melhorado', self.u_enf, agora)
        self.assertEqual(dict(cs.diarias(i)), {'enfermaria': 2, 'uti': 1})
        c = cs.atualizar(cs.obter(i), self.u_fat)
        d = {x.acomodacao: x for x in c.itens.filter(origem='diaria')}
        self.assertEqual((d['enfermaria'].quantidade, d['enfermaria'].valor_unitario), (2, D('300')))
        self.assertEqual(d['uti'].valor_unitario, D('1200'))  # preço específico do convênio
        self.assertEqual(d['uti'].tabela, '18')
        c.refresh_from_db()
        self.assertEqual(c.valor_total, D('1800'))

    def test_mesmo_dia_cobra_uma_diaria(self):
        i = self.internar(dias=0)
        self.assertEqual(dict(cs.diarias(i)), {'enfermaria': 1})

    def test_farmacia_liquida_de_devolucao_e_estorno(self):
        i = self.internar()
        p = rx.prescrever(i, self.medico, self.u_enf, [
            {'tipo': 'medicamento', 'medicamento': self.m_cef, 'dose': '1 g', 'via': 'EV', 'frequencia': 'h12'}])
        it = p.itens.get()
        d1 = fi.dispensar_prescricao(p, self.u_farm, [{'item': it, 'produto': self.cef, 'quantidade': D('4')}])
        d2 = fi.dispensar_prescricao(p, self.u_farm, [{'item': it, 'produto': self.cef, 'quantidade': D('2')}])
        c = cs.atualizar(cs.obter(i), self.u_fat)
        farm = c.itens.filter(origem='farmacia')
        self.assertEqual(sorted(x.quantidade for x in farm), [2, 4])
        self.assertEqual(farm.first().valor_unitario, D('12.50'))  # sem tabela: custo médio
        self.assertEqual(farm.first().tabela, '00')
        cs.ajustar(c.itens.get(item_dispensacao__dispensacao=d1), valor_unitario=D('20'))
        fs.devolver(d1.itens.get(), D('1'), 'estoque', self.u_farm)
        fs.estornar(d2, self.u_farm, 'Engano')
        c = cs.atualizar(c, self.u_fat)
        farm = c.itens.get(origem='farmacia')
        self.assertEqual((farm.quantidade, farm.valor_unitario), (3, D('20')))  # preço ajustado preservado
        with self.assertRaisesMessage(ErroInternacao, 'devolução'):
            cs.ajustar(farm, quantidade=D('5'))
        with self.assertRaisesMessage(ErroInternacao, 'Só lançamentos manuais'):
            cs.remover(farm)

    def test_lancamento_manual_e_regras(self):
        i = self.internar()
        c = cs.obter(i)
        with self.assertRaisesMessage(ErroInternacao, 'descrição'):
            cs.lancar(c, self.u_fat, 'taxa', '', D('1'), D('10'))
        it = cs.lancar(c, self.u_fat, 'procedimento', 'Visita hospitalar', D('2'), D('80'), codigo='10102019',
                       medico=self.medico)
        self.assertEqual((it.tabela, it.valor_total), ('22', D('160')))
        cs.ajustar(it, quantidade=D('3'))
        c.refresh_from_db()
        self.assertEqual(c.valor_total, D('240'))
        cs.atualizar(c)
        diaria = c.itens.get(origem='diaria')
        with self.assertRaisesMessage(ErroInternacao, 'permanência'):
            cs.ajustar(diaria, valor_unitario=D('1'))
        cs.remover(it)
        self.assertFalse(c.itens.filter(origem='manual').exists())

    def test_pendencias_bloqueiam_fechamento(self):
        i = self.internar()
        c = cs.obter(i)
        with self.assertRaisesMessage(ErroInternacao, 'ainda está internado'):
            cs.fechar(c, self.u_fat)
        i.carteirinha = ''
        i.save()
        si.dar_alta(i, 'melhorado', self.u_enf)
        cs.lancar(c, self.u_fat, 'taxa', 'Taxa de sala', D('1'), D('0'))
        with self.assertRaises(ErroInternacao) as e:
            cs.fechar(c, self.u_fat)
        self.assertIn('carteirinha', str(e.exception))
        self.assertIn('Taxa de sala: sem valor', str(e.exception))
        c.refresh_from_db()
        self.assertEqual(c.status, 'aberta')

    def test_faturar_convenio_gera_resumo_de_internacao(self):
        i = self.internar()
        si.dar_alta(i, 'obito', self.u_enf)
        c = cs.obter(i)
        cs.lancar(c, self.u_fat, 'procedimento', 'Visita hospitalar', D('1'), D('80'), codigo='10102019',
                  medico=self.medico)
        with self.assertRaisesMessage(ErroInternacao, 'Feche'):
            cs.faturar(c, self.u_fat)
        cs.fechar(c, self.u_fat)
        with self.assertRaisesMessage(ErroInternacao, 'fechada'):
            cs.lancar(c, self.u_fat, 'taxa', 'X', D('1'), D('1'))
        c = cs.faturar(c, self.u_fat)
        g = GuiaTISS.objects.get()
        self.assertEqual((g.tipo, g.conta, g.valor_total, g.numero_guia_operadora, g.cid),
                         ('resumo_internacao', c, c.valor_total, 'G-77', 'J18.9'))
        lote = LoteTISS.objects.create(clinica=self.clinica, operadora=self.op, numero=1, competencia='2026-12')
        g.lote, g.status = lote, 'em_lote'
        g.save()
        self.assertEqual(tiss.validar_lote(lote), [])
        xml = tiss.gerar_xml(lote)[0].decode('iso-8859-1')
        for trecho in ('guiaResumoInternacao', '<ans:motivoEncerramento>41</ans:motivoEncerramento>',
                       '<ans:diagnostico>J189</ans:diagnostico>', '<ans:codigoProcedimento>10102019',
                       '<ans:codigoDespesa>05</ans:codigoDespesa>', 'G-77'):
            self.assertIn(trecho, xml)
        with self.assertRaisesMessage(ErroInternacao, 'em lote'):
            cs.estornar_faturamento(c)

    def test_faturar_particular_e_estornar(self):
        i = self.internar(convenio=False)
        si.dar_alta(i, 'curado', self.u_enf)
        c = cs.fechar(cs.obter(i), self.u_fat)
        c = cs.faturar(c, self.u_fat)
        self.assertEqual((c.lancamento.tipo, c.lancamento.valor), ('receita', D('900')))
        self.assertFalse(GuiaTISS.objects.exists())
        lanc = c.lancamento
        c = cs.estornar_faturamento(c)
        lanc.refresh_from_db()
        self.assertEqual((c.status, lanc.status), ('fechada', 'cancelado'))
        cs.reabrir(c)


class TelasTests(Base):
    def test_conta_tela_e_faturamento(self):
        i = self.internar()
        si.dar_alta(i, 'melhorado', self.u_enf)
        self.entrar(self.u_fat)
        url = reverse('internacao:conta', args=[i.pk])
        r = self.client.get(url)
        self.assertContains(r, 'Diária de enfermaria')
        r = self.client.post(reverse('internacao:conta_lancar', args=[i.pk]),
                             {'grupo': 'taxa', 'descricao': 'Taxa de sala', 'quantidade': '1', 'valor_unitario': '50,00'})
        self.assertRedirects(r, url)
        self.client.post(reverse('internacao:conta_acao', args=[i.pk]), {'acao': 'fechar'})
        self.client.post(reverse('internacao:conta_acao', args=[i.pk]), {'acao': 'faturar'})
        self.assertEqual(GuiaTISS.objects.get().valor_total, D('950'))
        self.assertContains(self.client.get(reverse('internacao:contas')), 'Maria Souza')
        self.assertContains(self.client.get(reverse('internacao:conta_imprimir', args=[i.pk])),
                            'GUIA DE RESUMO DE INTERNAÇÃO')
        r = self.client.get(reverse('convenios:guia_imprimir', args=[GuiaTISS.objects.get().pk]))
        self.assertRedirects(r, reverse('internacao:conta_imprimir', args=[i.pk]), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse('internacao:preco_list')).status_code, 200)

    def test_enfermagem_ve_mas_nao_fatura(self):
        i = self.internar()
        self.entrar(self.u_enf)
        self.assertContains(self.client.get(reverse('internacao:detalhe', args=[i.pk])), 'Conta hospitalar')
        self.assertContains(self.client.get(reverse('internacao:solicitacao_imprimir', args=[i.pk])),
                            'GUIA DE SOLICITAÇÃO DE INTERNAÇÃO')
        self.assertEqual(self.client.get(reverse('internacao:conta', args=[i.pk])).status_code, 200)
        r = self.client.post(reverse('internacao:conta_acao', args=[i.pk]), {'acao': 'atualizar'})
        self.assertEqual(r.status_code, 403)

    def test_lote_separa_tipos(self):
        i = self.internar()
        si.dar_alta(i, 'melhorado', self.u_enf)
        cs.faturar(cs.fechar(cs.obter(i), self.u_fat), self.u_fat)
        GuiaTISS.objects.create(clinica=self.clinica, tipo='sp_sadt', paciente=self.pac, medico=self.medico,
                                operadora=self.op, numero_guia='X1', carteirinha='0001',
                                data_atendimento=timezone.localdate(), codigo_procedimento='40301010',
                                quantidade=1, valor_unitario=D('20'))
        self.entrar(self.u_fat)
        self.client.post(reverse('convenios:lotes'), {'operadora': self.op.pk,
                                                      'competencia': timezone.localdate().strftime('%Y-%m')})
        self.assertEqual(LoteTISS.objects.count(), 2)
        for lote in LoteTISS.objects.all():
            self.assertEqual(lote.guias.values('tipo').distinct().count(), 1)
