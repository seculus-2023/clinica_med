from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Medicamento, Medico, Paciente
from contas.models import Clinica, Perfil, Usuario, Vinculo
from estoque.models import MovimentoEstoque, Produto
from internacao import prescricao as rx
from internacao import services as si
from internacao.forms import criar_leitos
from internacao.models import Internacao, Leito, Unidade

from . import internacao as fi
from .models import Dispensacao
from .services import ErroFarmacia

D = Decimal
HOJE = timezone.localdate()


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Hospital')
        farm = Perfil.objects.create(clinica=cls.clinica, nome='Farmácia', permissoes={'farmacia': 'editar'})
        enf = Perfil.objects.create(clinica=cls.clinica, nome='Enfermagem',
                                    permissoes={'farmacia': 'ver', 'internacao': 'editar'})
        cls.u_farm = Usuario.objects.create_user('farm', password='x')
        cls.u_enf = Usuario.objects.create_user('enf', password='x')
        Vinculo.objects.create(usuario=cls.u_farm, clinica=cls.clinica, perfil=farm)
        Vinculo.objects.create(usuario=cls.u_enf, clinica=cls.clinica, perfil=enf)
        cls.medico = Medico.objects.create(clinica=cls.clinica, nome='Dr. Paulo', registro='1234', uf_registro='SP')
        cls.pac = Paciente.objects.create(clinica=cls.clinica, nome='Maria Souza')
        cls.m_cef = Medicamento.objects.create(clinica=cls.clinica, nome='Ceftriaxona 1g', principio_ativo='CEFTRIAXONA')
        cls.m_morf = Medicamento.objects.create(clinica=cls.clinica, nome='Morfina 10mg/mL', principio_ativo='MORFINA',
                                                controlado=True)
        u = Unidade.objects.create(clinica=cls.clinica, nome='Clínica médica')
        criar_leitos(u, 2, '2')

    def setUp(self):
        self.cef = Produto.objects.create(clinica=self.clinica, nome='Ceftriaxona 1g frasco-ampola',
                                          categoria='medicamento', medicamento=self.m_cef, unidade='fr')
        self.morf = Produto.objects.create(clinica=self.clinica, nome='Morfina 10mg ampola', categoria='medicamento',
                                           medicamento=self.m_morf, unidade='amp')
        for prod, lote in ((self.cef, 'C1'), (self.morf, 'M1')):
            MovimentoEstoque.objects.create(clinica=self.clinica, produto=prod, tipo='entrada', quantidade=20,
                                            lote=lote, validade=HOJE + timedelta(days=200), custo_unitario=D('2'))
        i = Internacao(clinica=self.clinica, paciente=self.pac, medico=self.medico, motivo='Pneumonia',
                       data_admissao=timezone.now() - timedelta(days=1))
        self.i = si.internar(i, Leito.objects.get(codigo='2-01'), self.u_enf)
        self.p = rx.prescrever(self.i, self.medico, self.u_enf, [
            {'tipo': 'medicamento', 'medicamento': self.m_cef, 'dose': '1 g', 'via': 'EV', 'frequencia': 'h12'},
            {'tipo': 'medicamento', 'medicamento': self.m_morf, 'dose': '2 mg', 'via': 'EV', 'frequencia': 'sn'},
            {'tipo': 'dieta', 'descricao': 'Dieta branda', 'frequencia': 'continuo'},
        ])
        self.it_cef = self.p.itens.get(medicamento=self.m_cef)
        self.it_morf = self.p.itens.get(medicamento=self.m_morf)

    def entrar(self, u):
        self.client.force_login(u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()


class DispensacaoInternacaoTests(Base):
    def test_linhas_sugerem_produto_e_quantidade(self):
        ls = {ln['item'].pk: ln for ln in fi.linhas(self.p)}
        self.assertEqual(set(ls), {self.it_cef.pk, self.it_morf.pk})  # dieta não é dispensada
        self.assertEqual(ls[self.it_cef.pk]['produto'], self.cef)
        self.assertEqual(ls[self.it_cef.pk]['quantidade'], 2)       # 12/12h em 24h
        self.assertTrue(ls[self.it_cef.pk]['marcado'])
        self.assertFalse(ls[self.it_morf.pk]['marcado'])             # SN: farmacêutico decide
        self.assertEqual(fi.prescricoes_ativas(self.clinica)[0]['situacao'], 'pendente')

    def test_dispensa_baixa_estoque_e_atualiza_situacao(self):
        disp = fi.dispensar_prescricao(self.p, self.u_farm, [
            {'item': self.it_cef, 'produto': self.cef, 'quantidade': D('2')},
            {'item': self.it_morf, 'produto': self.morf, 'quantidade': D('3')}])
        self.assertEqual((disp.finalidade, disp.prescricao_internacao, disp.medico),
                         ('administracao', self.p, self.medico))
        self.cef.refresh_from_db()
        self.assertEqual(self.cef.saldo, 18)
        self.assertEqual(disp.itens.get(produto=self.morf).item_internacao, self.it_morf)
        self.assertTrue(disp.itens.get(produto=self.morf).controlado)  # controlado aceito pela prescrição
        self.assertEqual(fi.prescricoes_ativas(self.clinica)[0]['situacao'], 'atendida')
        ls = {ln['item'].pk: ln for ln in fi.linhas(self.p)}
        self.assertEqual(ls[self.it_cef.pk]['dispensado'], 2)
        self.assertFalse(ls[self.it_cef.pk]['marcado'])

    def test_regras(self):
        with self.assertRaisesMessage(ErroFarmacia, 'Marque ao menos'):
            fi.dispensar_prescricao(self.p, self.u_farm, [])
        with self.assertRaisesMessage(ErroFarmacia, 'escolha o produto'):
            fi.dispensar_prescricao(self.p, self.u_farm, [{'item': self.it_cef, 'produto': None,
                                                          'quantidade': D('1')}])
        rx.suspender_item(self.it_cef, self.u_enf, 'Troca')
        self.it_cef.refresh_from_db()
        with self.assertRaisesMessage(ErroFarmacia, 'suspenso'):
            fi.dispensar_prescricao(self.p, self.u_farm, [{'item': self.it_cef, 'produto': self.cef,
                                                          'quantidade': D('1')}])
        novo = rx.prescrever(self.i, self.medico, self.u_enf, [
            {'tipo': 'medicamento', 'medicamento': self.m_cef, 'dose': '2 g', 'via': 'EV', 'frequencia': 'h24'}])
        self.p.refresh_from_db()
        with self.assertRaisesMessage(ErroFarmacia, 'substituída'):
            fi.dispensar_prescricao(self.p, self.u_farm, [{'item': self.it_morf, 'produto': self.morf,
                                                          'quantidade': D('1')}])
        si.dar_alta(self.i, 'melhorado', self.u_enf)
        novo.refresh_from_db()
        with self.assertRaisesMessage(ErroFarmacia, 'encerrada'):
            fi.dispensar_prescricao(novo, self.u_farm, [{'item': novo.itens.get(), 'produto': self.cef,
                                                        'quantidade': D('1')}])


class TelasTests(Base):
    def test_fila_dispensar_e_checagem(self):
        self.entrar(self.u_farm)
        r = self.client.get(reverse('farmacia:painel'))
        self.assertContains(r, 'aguardando dispensação')
        r = self.client.get(reverse('farmacia:internacao'))
        self.assertContains(r, 'Maria Souza')
        url = reverse('farmacia:internacao_dispensar', args=[self.p.pk])
        r = self.client.get(url)
        self.assertContains(r, 'Ceftriaxona 1g frasco-ampola')
        r = self.client.post(url, {f'dispensar_{self.it_cef.pk}': 'on', f'produto_{self.it_cef.pk}': self.cef.pk,
                                   f'quantidade_{self.it_cef.pk}': '2', f'produto_{self.it_morf.pk}': '',
                                   f'quantidade_{self.it_morf.pk}': '0'})
        disp = Dispensacao.objects.get()
        self.assertRedirects(r, reverse('farmacia:detalhe', args=[disp.pk]))
        self.assertContains(self.client.get(reverse('farmacia:detalhe', args=[disp.pk])), 'Prescrição de internação')
        self.assertContains(self.client.get(reverse('farmacia:internacao')), 'Nenhuma prescrição aguardando')
        self.entrar(self.u_enf)
        r = self.client.get(reverse('internacao:checagem', args=[self.i.pk]))
        self.assertContains(r, 'Farmácia: 2 dispensado(s)')
        self.assertContains(r, 'Aguardando a farmácia')  # a morfina ainda não foi dispensada

    def test_so_ver_nao_dispensa(self):
        self.entrar(self.u_enf)
        url = reverse('farmacia:internacao_dispensar', args=[self.p.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self.client.post(url, {f'dispensar_{self.it_cef.pk}': 'on', f'produto_{self.it_cef.pk}': self.cef.pk,
                                   f'quantidade_{self.it_cef.pk}': '2'})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Dispensacao.objects.exists())
