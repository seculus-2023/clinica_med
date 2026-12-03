from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from agenda.models import Agendamento
from cadastros.models import Medicamento, Medico, Paciente, TipoAtendimento
from contas.models import MODULOS, Clinica, Perfil, Usuario, Vinculo
from documentos.models import Documento
from prontuario.models import Atendimento


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica Teste')
        admin = Perfil.objects.create(clinica=cls.clinica, nome='Administrador',
                                      permissoes={m: 'editar' for m, _ in MODULOS})
        perfil_med = Perfil.objects.create(clinica=cls.clinica, nome='Médico', menu_consultorio=True,
                                           permissoes={'agenda': 'ver', 'consultorio': 'editar'})
        cls.perfil_rec = Perfil.objects.create(clinica=cls.clinica, nome='Recepção',
                                               permissoes={'agenda': 'editar', 'dashboard': 'ver'})
        cls.u_med = Usuario.objects.create_user('dra', password='x')
        cls.u_med2 = Usuario.objects.create_user('dr2', password='x')
        cls.u_bloq = Usuario.objects.create_user('dr3', password='x')
        cls.u_adm = Usuario.objects.create_user('adm', password='x')
        cls.u_adm_med = Usuario.objects.create_user('admmed', password='x')
        for u, p in ((cls.u_med, perfil_med), (cls.u_med2, perfil_med), (cls.u_bloq, cls.perfil_rec),
                     (cls.u_adm, admin), (cls.u_adm_med, admin)):
            Vinculo.objects.create(usuario=u, clinica=cls.clinica, perfil=p)
        cls.medico = Medico.objects.create(clinica=cls.clinica, nome='Dra. Ana', registro='1234', uf_registro='SP',
                                           usuario=cls.u_med)
        cls.medico2 = Medico.objects.create(clinica=cls.clinica, nome='Dr. Bruno', usuario=cls.u_med2)
        cls.bloqueado = Medico.objects.create(clinica=cls.clinica, nome='Dr. Caio', usuario=cls.u_bloq)
        cls.medico_adm = Medico.objects.create(clinica=cls.clinica, nome='Dr. Diretor', usuario=cls.u_adm_med)
        cls.tipo = TipoAtendimento.objects.create(clinica=cls.clinica, nome='Consulta', duracao_minutos=30)
        cls.pac = Paciente.objects.create(clinica=cls.clinica, nome='Maria Souza', cpf='123.456.789-00')
        cls.amox = Medicamento.objects.create(clinica=cls.clinica, nome='Amoxicilina 500mg',
                                              posologia_padrao='1 cápsula de 8/8h')
        cls.clona = Medicamento.objects.create(clinica=cls.clinica, nome='Clonazepam 2mg', controlado=True)

    def setUp(self):
        base = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        self.ag = Agendamento.objects.create(clinica=self.clinica, paciente=self.pac, medico=self.medico,
                                             tipo=self.tipo, inicio=base, notificar=False, status='aguardando')
        self.ag2 = Agendamento.objects.create(clinica=self.clinica, paciente=self.pac, medico=self.medico2,
                                              tipo=self.tipo, inicio=base, notificar=False)

    def entrar(self, u):
        self.client.force_login(u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def abrir(self):
        self.entrar(self.u_med)
        self.client.post(reverse('consultorio:iniciar', args=[self.ag.pk]))
        return Atendimento.objects.get(agendamento=self.ag)


class AcessoTests(Base):
    def test_so_medico_liberado_entra(self):
        self.entrar(self.u_med)
        r = self.client.get(reverse('consultorio:fila'))
        self.assertContains(r, 'Maria Souza')
        self.assertContains(r, reverse('consultorio:fila'))  # item no menu

    def test_administrador_sem_vinculo_de_medico_nao_entra(self):
        self.entrar(self.u_adm)
        r = self.client.get(reverse('consultorio:fila'))
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, 'exclusivo para médicos', status_code=403)

    def test_medico_com_perfil_sem_consultorio_nao_entra(self):
        self.entrar(self.u_bloq)
        r = self.client.get(reverse('consultorio:fila'))
        self.assertEqual(r.status_code, 403)
        self.assertNotContains(r, 'bi-hospital"></i>Consultório', status_code=403)  # sem o item no menu

    def test_medico_inativo_nao_entra(self):
        Medico.objects.filter(pk=self.medico.pk).update(ativo=False)
        self.entrar(self.u_med)
        self.assertEqual(self.client.get(reverse('consultorio:fila')).status_code, 403)

    def test_nao_ve_nem_atende_paciente_de_outro_medico(self):
        self.entrar(self.u_med)
        r = self.client.get(reverse('consultorio:fila'))
        self.assertEqual([a.pk for a in r.context['ags']], [self.ag.pk])
        self.assertEqual(self.client.post(reverse('consultorio:iniciar', args=[self.ag2.pk])).status_code, 404)
        self.entrar(self.u_med2)
        self.client.post(reverse('consultorio:iniciar', args=[self.ag2.pk]))
        outro = Atendimento.objects.get(agendamento=self.ag2)
        self.entrar(self.u_med)
        self.assertEqual(self.client.get(reverse('consultorio:atendimento', args=[outro.pk])).status_code, 404)


class AtendimentoTests(Base):
    def test_atender_abre_registro_e_muda_status(self):
        a = self.abrir()
        self.ag.refresh_from_db()
        self.assertEqual(self.ag.status, 'em_atendimento')
        self.assertEqual(a.medico, self.medico)
        # atender de novo retoma o mesmo registro
        self.client.post(reverse('consultorio:iniciar', args=[self.ag.pk]))
        self.assertEqual(Atendimento.objects.filter(agendamento=self.ag).count(), 1)
        r = self.client.get(reverse('consultorio:atendimento', args=[a.pk]))
        self.assertContains(r, 'Finalizar atendimento')

    def test_salvar_por_ajax_e_finalizar(self):
        a = self.abrir()
        url = reverse('consultorio:atendimento', args=[a.pk])
        r = self.client.post(url, {'tipo': 'consulta', 'queixa_principal': 'Dor de garganta', 'pa_sistolica': '120',
                                   'pa_diastolica': '80'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r.json()['ok'], True)
        a.refresh_from_db()
        self.assertEqual(a.queixa_principal, 'Dor de garganta')
        self.client.post(url, {'tipo': 'consulta', 'queixa_principal': 'Dor de garganta', 'finalizar': '1'})
        a.refresh_from_db()
        self.ag.refresh_from_db()
        self.assertTrue(a.finalizado)
        self.assertEqual(self.ag.status, 'concluido')
        # registro assinado não muda mais
        r = self.client.post(url, {'tipo': 'consulta', 'queixa_principal': 'Outro'},
                             HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r.status_code, 409)
        a.refresh_from_db()
        self.assertEqual(a.queixa_principal, 'Dor de garganta')
        self.assertContains(self.client.get(url), 'Registro assinado')

    def test_atendimento_avulso(self):
        self.entrar(self.u_med)
        r = self.client.post(reverse('consultorio:avulso'), {'paciente': self.pac.pk})
        a = Atendimento.objects.get(agendamento__isnull=True)
        self.assertRedirects(r, reverse('consultorio:atendimento', args=[a.pk]))


class DocumentosTests(Base):
    def emitir(self, a, tipo, dados):
        return self.client.post(reverse('consultorio:emitir', args=[a.pk, tipo]), dados)

    def test_receita_separa_controlado_em_receituario_especial(self):
        a = self.abrir()
        self.emitir(a, 'receita', {
            'med_id': [self.amox.pk, self.clona.pk, ''], 'med_txt': ['Amoxicilina 500mg', 'Clonazepam 2mg',
                                                                    'Soro fisiológico nasal'],
            'quantidade': ['1 cx', '30 comp', '1 fr'], 'posologia': ['8/8h', '1 à noite', 'nas narinas'],
            'orientacoes': 'Beber água'})
        comum = Documento.objects.get(atendimento=a, tipo='receita')
        especial = Documento.objects.get(atendimento=a, tipo='receita_especial')
        self.assertEqual([i.nome for i in comum.itens.all()], ['Amoxicilina 500mg', 'Soro fisiológico nasal'])
        self.assertEqual([i.medicamento for i in especial.itens.all()], [self.clona])
        self.assertEqual(comum.conteudo, 'Beber água')
        self.assertEqual(comum.agendamento, self.ag)

    def test_receita_vazia_nao_emite(self):
        a = self.abrir()
        self.emitir(a, 'receita', {'med_id': [''], 'med_txt': [''], 'quantidade': [''], 'posologia': ['']})
        self.assertFalse(Documento.objects.filter(atendimento=a).exists())

    def test_atestado_so_leva_cid_com_autorizacao(self):
        a = self.abrir()
        self.emitir(a, 'atestado', {'dias': '3', 'inicio': '2026-12-03', 'cid': 'J02.9'})
        d = Documento.objects.get(atendimento=a, tipo='atestado')
        self.assertEqual((d.dias, d.cid), (3, ''))
        self.assertIn('3 dia(s)', d.conteudo)
        self.assertIn('de 03/12/2026 a 05/12/2026', d.conteudo)
        self.emitir(a, 'atestado', {'dias': '1', 'cid': 'J02.9', 'incluir_cid': '1'})
        self.assertEqual(Documento.objects.filter(atendimento=a, tipo='atestado').order_by('pk').last().cid, 'J02.9')

    def test_declaracao_exames_encaminhamento_e_laudo(self):
        a = self.abrir()
        self.emitir(a, 'declaracao', {'acompanhante': 'João'})
        self.emitir(a, 'exames', {'exame': ['Hemograma'], 'outros': 'Raio-X de tórax', 'indicacao': 'Febre'})
        self.emitir(a, 'encaminhamento', {'destino': 'Otorrinolaringologia', 'motivo': 'Amigdalite de repetição'})
        self.emitir(a, 'laudo', {'titulo': 'Relatório', 'texto': 'Paciente {paciente} em acompanhamento.'})
        tipos = set(Documento.objects.filter(atendimento=a).values_list('tipo', flat=True))
        self.assertEqual(tipos, {'declaracao', 'exames', 'encaminhamento', 'laudo'})
        a.refresh_from_db()
        self.assertEqual(a.exames_solicitados, 'Hemograma\nRaio-X de tórax')
        self.assertIn('Maria Souza', Documento.objects.get(atendimento=a, tipo='laudo').conteudo)

    def test_emitir_e_imprimir_todos(self):
        a = self.abrir()
        r = self.emitir(a, 'declaracao', {'imprimir': '1'})
        d = Documento.objects.get(atendimento=a)
        self.assertRedirects(r, f"{reverse('consultorio:imprimir', args=[a.pk])}?docs={d.pk}")
        r = self.client.get(reverse('consultorio:imprimir', args=[a.pk]))
        self.assertContains(r, 'Declaração de comparecimento')
        self.assertContains(r, d.codigo_verificacao)

    def test_excluir_so_antes_de_finalizar(self):
        a = self.abrir()
        self.emitir(a, 'declaracao', {})
        d = Documento.objects.get(atendimento=a)
        self.client.post(reverse('consultorio:excluir', args=[a.pk, d.pk]))
        self.assertFalse(Documento.objects.filter(pk=d.pk).exists())
        self.emitir(a, 'declaracao', {})
        d = Documento.objects.get(atendimento=a)
        self.client.post(reverse('consultorio:atendimento', args=[a.pk]), {'tipo': 'consulta', 'finalizar': '1'})
        self.client.post(reverse('consultorio:excluir', args=[a.pk, d.pk]))
        self.assertTrue(Documento.objects.filter(pk=d.pk).exists())

    def test_repetir_receita_anterior(self):
        a = self.abrir()
        self.emitir(a, 'receita', {'med_id': [self.amox.pk], 'med_txt': ['x'], 'quantidade': ['1 cx'],
                                   'posologia': ['8/8h']})
        rec = Documento.objects.get(atendimento=a)
        self.client.post(reverse('consultorio:atendimento', args=[a.pk]), {'tipo': 'consulta', 'finalizar': '1'})
        self.entrar(self.u_med)
        r = self.client.post(reverse('consultorio:avulso'), {'paciente': self.pac.pk})
        novo = Atendimento.objects.get(agendamento__isnull=True)
        r = self.client.get(reverse('consultorio:atendimento', args=[novo.pk]) + f'?repetir={rec.pk}')
        self.assertEqual(r.context['linhas'][0]['posologia'], '8/8h')
        self.assertEqual(r.context['aba'], 'receita')


class EntradaEMenuTests(Base):
    def test_medico_cai_no_consultorio_ao_entrar(self):
        self.client.force_login(self.u_med)
        r = self.client.get(reverse('contas:selecionar_clinica'))
        self.assertRedirects(r, reverse('consultorio:fila'))
        self.assertRedirects(self.client.get('/'), reverse('consultorio:fila'))

    def test_demais_usuarios_seguem_para_o_dashboard(self):
        for u in (self.u_adm, self.u_bloq):
            self.client.force_login(u)
            r = self.client.get(reverse('contas:selecionar_clinica'))
            self.assertRedirects(r, reverse('painel:dashboard'), fetch_redirect_response=False)

    def test_medico_administrador_tem_tudo_com_menu_completo(self):
        self.client.force_login(self.u_adm_med)
        r = self.client.get(reverse('contas:selecionar_clinica'))
        self.assertRedirects(r, reverse('painel:dashboard'), fetch_redirect_response=False)
        r = self.client.get(reverse('painel:dashboard'))
        self.assertContains(r, reverse('consultorio:fila'))       # Consultório no menu completo
        self.assertContains(r, reverse('financeiro:lancamentos'))
        self.assertNotContains(r, 'Pacientes do dia')
        self.assertNotContains(r, 'Voltar ao menu do médico')
        ag = Agendamento.objects.create(clinica=self.clinica, paciente=self.pac, medico=self.medico_adm,
                                        tipo=self.tipo, inicio=self.ag.inicio, notificar=False)
        self.client.post(reverse('consultorio:iniciar', args=[ag.pk]))
        self.assertTrue(Atendimento.objects.filter(agendamento=ag, medico=self.medico_adm).exists())

    def test_perfil_so_visualizar_nao_atende(self):
        perfil = Perfil.objects.create(clinica=self.clinica, nome='Médico consulta',
                                       permissoes={'consultorio': 'ver'})
        Vinculo.objects.filter(usuario=self.u_med2).update(perfil=perfil)
        self.entrar(self.u_med2)
        r = self.client.get(reverse('consultorio:fila'))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, reverse('consultorio:iniciar', args=[self.ag2.pk]))
        r = self.client.post(reverse('consultorio:iniciar', args=[self.ag2.pk]))
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, 'só permite visualizar', status_code=403)
        self.assertFalse(Atendimento.objects.filter(agendamento=self.ag2).exists())

    def test_menu_do_medico_e_troca_para_o_completo(self):
        self.entrar(self.u_med)
        r = self.client.get(reverse('consultorio:fila'))
        self.assertContains(r, 'Pacientes do dia')
        self.assertContains(r, reverse('consultorio:historico'))
        self.assertNotContains(r, reverse('financeiro:lancamentos'))
        self.assertContains(r, 'Menu completo da clínica')  # o perfil dá acesso à agenda
        self.client.post(reverse('consultorio:trocar_menu'), {'menu': 'completo'})
        r = self.client.get(reverse('consultorio:fila'))
        self.assertContains(r, 'Voltar ao menu do médico')
        self.assertContains(r, reverse('agenda:calendario'))
        self.client.post(reverse('consultorio:trocar_menu'), {'menu': 'medico'})
        self.assertContains(self.client.get(reverse('consultorio:fila')), 'Menu completo da clínica')

    def test_usuario_comum_nao_ve_menu_do_medico(self):
        self.entrar(self.u_adm)
        r = self.client.get(reverse('painel:dashboard'))
        self.assertNotContains(r, 'Pacientes do dia')
        self.assertNotContains(r, 'Voltar ao menu do médico')

    def test_historico_so_do_proprio_medico(self):
        a = self.abrir()
        self.entrar(self.u_med2)
        self.client.post(reverse('consultorio:iniciar', args=[self.ag2.pk]))
        self.entrar(self.u_med)
        r = self.client.get(reverse('consultorio:historico'), {'q': 'Maria'})
        self.assertEqual([x.pk for x in r.context['atendimentos']], [a.pk])


class PerfisPadraoTests(TestCase):
    def test_perfis_padrao_incluem_enfermagem_e_recepcao(self):
        from contas.services import criar_perfis_padrao
        clinica = Clinica.objects.create(nome='Nova')
        perfis = criar_perfis_padrao(clinica)
        self.assertTrue({'Administrador', 'Médico', 'Enfermagem', 'Recepção', 'Farmácia', 'Financeiro',
                         'Call center'} <= set(perfis))
        self.assertEqual(perfis['Médico'].nivel('consultorio'), 'editar')
        self.assertTrue(perfis['Médico'].menu_consultorio)
        self.assertEqual(perfis['Administrador'].nivel('consultorio'), 'editar')
        self.assertFalse(perfis['Administrador'].menu_consultorio)
        for nome in ('Enfermagem', 'Recepção', 'Farmácia', 'Financeiro', 'Call center'):
            self.assertEqual(perfis[nome].nivel('consultorio'), 'nenhum', nome)
