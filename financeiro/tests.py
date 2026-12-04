from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from contas.models import Clinica, Perfil, Usuario, Vinculo

from .models import AutorizacaoPagamento, Lancamento


class AutorizacaoPagamentoTests(TestCase):
    """Despesas acima do limite da clínica só são baixadas depois de autorizadas."""

    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica Teste', limite_pagamento=Decimal('1000'))
        perfil = Perfil.objects.create(clinica=cls.clinica, nome='Financeiro',
                                       permissoes={'financeiro': 'editar', 'relatorios': 'ver'})
        cls.operador = Usuario.objects.create_user('operador', password='x')
        cls.gestor = Usuario.objects.create_user('gestor', password='x')
        Vinculo.objects.create(usuario=cls.operador, clinica=cls.clinica, perfil=perfil)
        Vinculo.objects.create(usuario=cls.gestor, clinica=cls.clinica, perfil=perfil, autoriza_pagamentos=True)

    def entrar(self, user):
        self.client.force_login(user)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def despesa(self, valor, tipo='despesa'):
        return Lancamento.objects.create(clinica=self.clinica, tipo=tipo, descricao='Aluguel', valor=Decimal(valor))

    def baixar(self, lan):
        self.client.post(reverse('financeiro:baixar', args=[lan.pk]), {'forma': 'pix'})
        lan.refresh_from_db()
        return lan

    def test_dentro_do_limite_baixa_direto(self):
        self.entrar(self.operador)
        self.assertEqual(self.baixar(self.despesa('1000')).status, 'pago')
        self.assertFalse(AutorizacaoPagamento.objects.exists())

    def test_receita_nao_exige_autorizacao(self):
        self.entrar(self.operador)
        self.assertEqual(self.baixar(self.despesa('5000', tipo='receita')).status, 'pago')

    def test_sem_limite_nao_exige_autorizacao(self):
        Clinica.objects.filter(pk=self.clinica.pk).update(limite_pagamento=0)
        self.entrar(self.operador)
        self.assertEqual(self.baixar(self.despesa('5000')).status, 'pago')

    def test_acima_do_limite_pede_autorizacao_e_libera_depois(self):
        lan = self.despesa('1500')
        self.entrar(self.operador)
        self.assertEqual(self.baixar(lan).status, 'pendente')
        self.baixar(lan)  # segunda tentativa não duplica o pedido
        pedido = AutorizacaoPagamento.objects.get()
        self.assertEqual((pedido.status, pedido.solicitado_por, pedido.valor), ('pendente', self.operador, lan.valor))

        # operador sem a flag não autoriza
        r = self.client.post(reverse('financeiro:autorizacao_decidir', args=[pedido.pk]), {'acao': 'autorizar'})
        self.assertEqual(r.status_code, 403)

        self.entrar(self.gestor)
        self.client.post(reverse('financeiro:autorizacao_decidir', args=[pedido.pk]),
                         {'acao': 'autorizar', 'observacao': 'ok'})
        pedido.refresh_from_db()
        self.assertEqual((pedido.status, pedido.decidido_por), ('autorizado', self.gestor))
        self.assertIsNotNone(pedido.decidido_em)

        self.entrar(self.operador)
        self.assertEqual(self.baixar(lan).status, 'pago')

    def test_valor_aumentado_depois_da_autorizacao_exige_nova(self):
        lan = self.despesa('1500')
        AutorizacaoPagamento.objects.create(clinica=self.clinica, lancamento=lan, valor=lan.valor,
                                            status='autorizado', decidido_por=self.gestor)
        Lancamento.objects.filter(pk=lan.pk).update(valor=Decimal('2000'))
        self.entrar(self.operador)
        self.assertEqual(self.baixar(lan).status, 'pendente')

    def test_negado_nao_libera(self):
        lan = self.despesa('1500')
        self.entrar(self.operador)
        self.baixar(lan)
        pedido = AutorizacaoPagamento.objects.get()
        self.entrar(self.gestor)
        self.client.post(reverse('financeiro:autorizacao_decidir', args=[pedido.pk]), {'acao': 'negar'})
        self.entrar(self.operador)
        self.assertEqual(self.baixar(lan).status, 'pendente')
        self.assertEqual(AutorizacaoPagamento.objects.filter(status='pendente').count(), 1)

    def test_autorizador_baixa_direto_e_fica_registrado(self):
        self.entrar(self.gestor)
        lan = self.baixar(self.despesa('1500'))
        self.assertEqual(lan.status, 'pago')
        a = AutorizacaoPagamento.objects.get()
        self.assertEqual((a.status, a.decidido_por), ('autorizado', self.gestor))

    def test_formulario_de_lancamento_nao_burla_o_limite(self):
        self.entrar(self.operador)
        r = self.client.post(reverse('financeiro:lancamento_novo'), {
            'tipo': 'despesa', 'descricao': 'Equipamento', 'valor': '3000,00', 'vencimento': '2026-12-03',
            'status': 'pago'})
        self.assertEqual(r.status_code, 302)
        lan = Lancamento.objects.get(descricao='Equipamento')
        self.assertEqual(lan.status, 'pendente')
        self.assertEqual(AutorizacaoPagamento.objects.get().lancamento, lan)

    def test_telas_e_relatorio(self):
        lan = self.despesa('1500')
        self.entrar(self.operador)
        self.baixar(lan)
        self.entrar(self.gestor)
        r = self.client.get(reverse('financeiro:autorizacoes'))
        self.assertContains(r, 'Aluguel')
        self.assertContains(r, 'Autorizar')
        r = self.client.get(reverse('financeiro:lancamentos'), {'de': '2000-01-01', 'ate': '2100-01-01'})
        self.assertContains(r, 'Aguardando autorização')
        r = self.client.get(reverse('painel:relatorios'), {'tipo': 'autorizacoes_pagamento'})
        self.assertContains(r, 'Aluguel')
        self.assertContains(r, 'operador')
        r = self.client.get(reverse('contas:configuracoes'))
        self.assertEqual(r.status_code, 403)  # perfil sem administrativo

    def test_configuracao_do_limite_e_flag_do_usuario(self):
        admin = Usuario.objects.create_user('adm', password='x')
        perfil = Perfil.objects.create(clinica=self.clinica, nome='Admin', permissoes={'administrativo': 'editar'})
        Vinculo.objects.create(usuario=admin, clinica=self.clinica, perfil=perfil)
        self.entrar(admin)
        r = self.client.get(reverse('contas:configuracoes'))
        self.assertContains(r, 'Limite para baixar pagamentos sem autorização')
        self.assertContains(r, 'App do médico')
        self.assertContains(r, 'App do paciente')
        self.assertContains(r, 'https://wa.me/?text=Instale%20o%20app%20do%20m%C3%A9dico')
        v = Vinculo.objects.get(usuario=self.operador)
        r = self.client.post(reverse('contas:usuario_editar', args=[v.pk]), {
            'username': 'operador', 'first_name': 'Op', 'perfil': v.perfil_id, 'ativo': 'on',
            'autoriza_pagamentos': 'on'})
        self.assertEqual(r.status_code, 302)
        v.refresh_from_db()
        self.assertTrue(v.autoriza_pagamentos)
