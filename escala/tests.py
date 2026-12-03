import json
from datetime import date, time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from contas.models import Clinica, Lembrete, Perfil, Usuario, Vinculo
from internacao.models import Unidade

from . import services as s
from .models import Alocacao, Alteracao, Escala, Profissional, Setor, Troca, Turno
from .services import ErroEscala

NOV, DEZ = date(2026, 11, 1), date(2026, 12, 1)


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Hospital')
        coord = Perfil.objects.create(clinica=cls.clinica, nome='Coordenação', permissoes={'escala': 'editar'})
        enf = Perfil.objects.create(clinica=cls.clinica, nome='Enfermagem',
                                    permissoes={'escala': 'ver', 'internacao': 'ver'})
        cls.u_coord = Usuario.objects.create_user('coord', password='x')
        cls.u_enf = Usuario.objects.create_user('enf', password='x')
        Vinculo.objects.create(usuario=cls.u_coord, clinica=cls.clinica, perfil=coord)
        Vinculo.objects.create(usuario=cls.u_enf, clinica=cls.clinica, perfil=enf)
        s.garantir_turnos(cls.clinica)
        cls.T = {t.sigla: t for t in Turno.objects.filter(clinica=cls.clinica)}
        cls.unidade = Unidade.objects.create(clinica=cls.clinica, nome='Clínica médica')
        cls.setor = Setor.objects.create(clinica=cls.clinica, nome='Clínica médica', unidade=cls.unidade,
                                         min_enf_dia=1, min_tec_dia=2, min_enf_noite=1, min_tec_noite=1)
        cls.uti = Setor.objects.create(clinica=cls.clinica, nome='UTI')
        P = Profissional.objects.create
        cls.ana = P(clinica=cls.clinica, nome='Ana Lima', categoria='enfermeiro', coren='123', coren_uf='SP',
                    setor=cls.setor, usuario=cls.u_enf)
        cls.bia = P(clinica=cls.clinica, nome='Bia Souza', categoria='tecnico', setor=cls.setor)
        cls.caio = P(clinica=cls.clinica, nome='Caio Reis', categoria='tecnico', setor=cls.setor)
        cls.davi = P(clinica=cls.clinica, nome='Davi Melo', categoria='auxiliar')

    def entrar(self, u):
        self.client.force_login(u)
        sess = self.client.session
        sess['clinica_id'] = self.clinica.pk
        sess.save()

    def escala(self, comp=DEZ, setor=None):
        return s.obter_escala(setor or self.setor, comp, self.u_coord)


class TurnoTests(Base):
    def test_horas_faixas_e_noturno(self):
        M, T, D, N = (self.T[k] for k in 'MTDN')
        self.assertEqual((M.horas, D.horas, N.horas), (6, 11, 11))  # D e N com 1h de intervalo
        self.assertEqual((M.faixas(), T.faixas(), D.faixas(), N.faixas()), (['M'], ['T'], ['M', 'T'], ['N']))
        self.assertEqual((N.minutos_noturnos(), D.minutos_noturnos()), (420, 0))
        t24 = Turno(clinica=self.clinica, sigla='P24', nome='24h', inicio=time(7), fim=time(7))
        self.assertEqual((t24.duracao_min, t24.faixas()), (1440, ['M', 'T', 'N']))


class GradeTests(Base):
    def test_salvar_alterar_apagar_e_log_apos_publicar(self):
        e = self.escala()
        n = s.salvar_grade(e, {(self.ana.pk, 1): 'd', (self.ana.pk, 2): 'FO', (self.bia.pk, 1): 'N'}, self.u_coord)
        self.assertEqual(n, 3)
        self.assertEqual(Alocacao.objects.get(profissional=self.ana, data=DEZ).turno, self.T['D'])
        self.assertEqual(Alocacao.objects.get(profissional=self.ana, data=DEZ.replace(day=2)).ausencia, 'FO')
        s.publicar(e, self.u_coord)
        n = s.salvar_grade(e, {(self.ana.pk, 1): 'D', (self.ana.pk, 2): '', (self.bia.pk, 1): 'M'}, self.u_coord,
                           'Troca')
        self.assertEqual(n, 2)
        self.assertFalse(Alocacao.objects.filter(profissional=self.ana, data=DEZ.replace(day=2)).exists())
        self.assertEqual(set(Alteracao.objects.values_list('antes', 'depois', 'motivo')),
                         {('FO', '', 'Troca'), ('N', 'M', 'Troca')})
        with self.assertRaisesMessage(ErroEscala, 'desconhecido'):
            s.salvar_grade(e, {(self.ana.pk, 3): 'XX'}, self.u_coord)

    def test_conflito_com_outro_setor(self):
        s.salvar_grade(self.escala(setor=self.uti), {(self.bia.pk, 5): 'N'}, self.u_coord)
        e = self.escala()
        with self.assertRaisesMessage(ErroEscala, 'já está escalado em UTI'):
            s.salvar_grade(e, {(self.bia.pk, 5): 'N', (self.ana.pk, 5): 'D'}, self.u_coord)
        self.assertFalse(e.alocacoes.exists())  # nada gravado quando há erro
        s.salvar_grade(e, {(self.bia.pk, 5): 'D', (self.bia.pk, 6): 'D'}, self.u_coord)  # só encostam no N: vale

    def test_alertas(self):
        e = self.escala()
        cel = {(self.ana.pk, 1): 'N', (self.ana.pk, 2): 'D'}           # descanso de 0h
        cel.update({(self.caio.pk, d): 'M' for d in range(1, 9)})       # 8 dias seguidos
        cel.update({(self.bia.pk, d): 'D' for d in range(10, 27)})      # 17 x 11h = 187h > 180h
        s.salvar_grade(e, cel, self.u_coord)
        av = ' | '.join(s.alertas(e))
        self.assertIn('Ana Lima: descanso de 0h entre 01/12 (N) e 02/12 (D)', av)
        self.assertIn('Caio Reis: 8 dias seguidos', av)
        self.assertIn('Bia Souza: 187h', av)
        self.assertIn('Equipe abaixo do mínimo: 01 manhã (0/1 enf., 1/2 téc.)', av)
        cob = s.cobertura(e)
        self.assertEqual((cob[1]['N'], cob[2]['M'], cob[10]['T']), ([1, 0], [1, 1], [0, 1]))

    def test_continuar_ciclo_12x36_do_mes_anterior(self):
        nov = self.escala(NOV)
        # 12x36 diurno nos dias pares de novembro (termina trabalhando no dia 30)
        s.salvar_grade(nov, {(self.bia.pk, d): 'D' for d in range(2, 31, 2)}, self.u_coord)
        s.salvar_grade(nov, {(self.caio.pk, d): ('FO' if d % 7 == 0 else 'M') for d in range(1, 31)}, self.u_coord)
        dez = self.escala()
        s.continuar_mes_anterior(dez, self.u_coord)
        bia = {a.data.day: a.codigo for a in dez.alocacoes.filter(profissional=self.bia)}
        self.assertEqual(sorted(bia), list(range(2, 32, 2)))  # folga no dia 1, trabalha no 2, 4...
        caio = {a.data.day: a.codigo for a in dez.alocacoes.filter(profissional=self.caio)}
        self.assertEqual(caio[1], 'M')
        self.assertEqual(caio[5], 'FO')  # ciclo de 7 dias: 05/12 repete 28/11, que era folga

    def test_horas_mes(self):
        e = self.escala()
        s.salvar_grade(e, {(self.ana.pk, 1): 'N', (self.ana.pk, 3): 'N', (self.ana.pk, 5): 'FE'}, self.u_coord)
        a = Alocacao.objects.get(profissional=self.ana, data=DEZ.replace(day=3))
        s.marcar_falta(a, self.u_coord, True, 'Atestado')
        r = s.horas_mes(self.clinica, DEZ)[0]
        self.assertEqual((r['plantoes'], r['horas'], r['noturnas'], r['faltas'], r['ausencias']),
                         (1, 11, 7, 1, '1 férias'))
        self.assertEqual(r['saldo'], 11 - 180)


class PlantaoTests(Base):
    def setUp(self):
        self.hoje = timezone.localdate()
        self.t24 = Turno.objects.create(clinica=self.clinica, sigla='P24', nome='Plantão 24h', inicio=time(0),
                                        fim=time(0))
        self.e = s.obter_escala(self.setor, self.hoje.replace(day=1), self.u_coord)
        s.salvar_grade(self.e, {(self.ana.pk, self.hoje.day): 'P24', (self.bia.pk, self.hoje.day): 'FO'},
                       self.u_coord)
        s.publicar(self.e, self.u_coord)
        self.a = Alocacao.objects.get(profissional=self.ana, data=self.hoje)

    def test_em_servico_falta_e_cobertura(self):
        self.assertEqual([x.profissional for x in s.em_servico(self.clinica)], [self.ana])
        s.marcar_falta(self.a, self.u_coord, True, 'Atestado')
        self.assertEqual(s.em_servico(self.clinica), [])
        s.cobrir(self.a, self.bia, self.u_coord)  # a folga da Bia vira o plantão
        bia = Alocacao.objects.get(profissional=self.bia, data=self.hoje)
        self.assertEqual((bia.codigo, bia.cobertura), ('P24', True))
        with self.assertRaisesMessage(ErroEscala, 'já tem P24'):
            s.cobrir(self.a, self.bia, self.u_coord)
        self.assertEqual(Alteracao.objects.filter(escala=self.e).count(), 2)

    def test_telas_plantao_minha_e_mapa(self):
        self.entrar(self.u_enf)
        self.assertContains(self.client.get(reverse('escala:plantao')), 'Em serviço agora')
        r = self.client.get(reverse('escala:minha'))
        self.assertContains(r, 'Plantão 24h')
        self.assertContains(self.client.get(reverse('internacao:mapa')), 'Enfermagem agora:')
        r = self.client.post(reverse('escala:alocacao_acao', args=[self.a.pk]), {'acao': 'falta'})
        self.assertEqual(r.status_code, 403)
        self.entrar(self.u_coord)
        self.client.post(reverse('escala:alocacao_acao', args=[self.a.pk]), {'acao': 'falta', 'motivo': 'Atestado'})
        self.a.refresh_from_db()
        self.assertTrue(self.a.falta)


class TelasTests(Base):
    def test_criar_editar_publicar_pela_tela(self):
        self.entrar(self.u_coord)
        r = self.client.get(reverse('escala:escalas') + '?mes=2026-12')
        self.assertContains(r, 'Criar escala')
        r = self.client.post(reverse('escala:escalas'), {'setor': self.setor.pk, 'mes': '2026-12'})
        e = Escala.objects.get()
        self.assertRedirects(r, reverse('escala:grade', args=[e.pk]))
        url = reverse('escala:grade', args=[e.pk])
        r = self.client.get(url)
        self.assertContains(r, 'Ana Lima')     # lotada no setor: já aparece na grade
        self.assertContains(r, 'Davi Melo')    # disponível para incluir
        grade = {str(self.ana.pk): {'1': 'D', '2': ''}, str(self.davi.pk): {'1': 'N'}}
        self.client.post(url, {'acao': 'salvar', 'grade': json.dumps(grade)})
        self.assertEqual(e.alocacoes.count(), 2)
        self.client.post(url, {'acao': 'publicar'})
        e.refresh_from_db()
        self.assertTrue(e.publicada)
        self.assertContains(self.client.get(reverse('escala:imprimir', args=[e.pk])), 'ESCALA DE ENFERMAGEM')
        self.assertContains(self.client.get(reverse('escala:horas') + '?mes=2026-12'), 'Davi Melo')
        for nome in ('profissional_list', 'turno_list', 'setor_list', 'profissional_novo'):
            self.assertEqual(self.client.get(reverse(f'escala:{nome}')).status_code, 200)

    def test_quem_so_visualiza_nao_ve_rascunho_nem_edita(self):
        e = self.escala()
        s.salvar_grade(e, {(self.ana.pk, 1): 'D'}, self.u_coord)
        self.entrar(self.u_enf)
        url = reverse('escala:grade', args=[e.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse('escala:escalas') + '?mes=2026-12'), 'Rascunho')
        s.publicar(e, self.u_coord)
        r = self.client.get(url)
        self.assertContains(r, 'Ana Lima')
        self.assertNotContains(r, 'Salvar escala')
        self.assertEqual(self.client.post(url, {'acao': 'salvar', 'grade': '{}'}).status_code, 403)

    def test_turno_sigla_reservada(self):
        self.entrar(self.u_coord)
        r = self.client.post(reverse('escala:turno_novo'), {'sigla': 'fo', 'nome': 'X', 'inicio': '07:00',
                                                            'fim': '13:00', 'intervalo_min': '0', 'cor': '#000000',
                                                            'ativo': 'on'})
        self.assertContains(r, 'reservado para folga')


class TrocaTests(Base):
    """Troca de plantão: o profissional pede, o colega aceita e a coordenação aprova."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        enf = Perfil.objects.get(clinica=cls.clinica, nome='Enfermagem')
        cls.u_edu = Usuario.objects.create_user('edu', password='x')
        cls.u_bia = Usuario.objects.create_user('bia', password='x')
        Vinculo.objects.create(usuario=cls.u_edu, clinica=cls.clinica, perfil=enf)
        Vinculo.objects.create(usuario=cls.u_bia, clinica=cls.clinica, perfil=enf)
        cls.edu = Profissional.objects.create(clinica=cls.clinica, nome='Edu Rocha', categoria='enfermeiro',
                                              setor=cls.setor, usuario=cls.u_edu)
        cls.bia.usuario = cls.u_bia
        cls.bia.save()
        cls.MES = s.mes_seguinte(timezone.localdate())

    def setUp(self):
        self.e = self.escala(self.MES)
        s.salvar_grade(self.e, {(self.ana.pk, 5): 'D', (self.edu.pk, 7): 'N', (self.edu.pk, 10): 'D',
                                (self.bia.pk, 5): 'M'}, self.u_coord)
        s.publicar(self.e, self.u_coord)

    def aloc(self, prof, dia):
        return Alocacao.objects.get(escala=self.e, profissional=prof, data=self.MES.replace(day=dia))

    def test_permuta_completa_altera_escala_e_registra(self):
        t = s.pedir_troca(self.aloc(self.ana, 5), self.edu, self.aloc(self.edu, 7), 'Consulta', self.u_enf)
        self.assertEqual(t.status, 'colega')
        self.assertTrue(Lembrete.objects.filter(usuario=self.u_edu, origem='escala').exists())
        with self.assertRaisesMessage(ErroEscala, 'Só o colega'):
            s.responder_troca(t, self.u_enf, True)
        s.responder_troca(t, self.u_edu, True)
        self.assertEqual(t.status, 'coordenacao')
        self.assertTrue(Lembrete.objects.filter(usuario=self.u_coord, titulo__contains='aprovar').exists())
        s.decidir_troca(t, self.u_coord, True)
        t.refresh_from_db()
        self.assertEqual(t.status, 'aprovada')
        self.assertEqual(self.aloc(self.edu, 5).turno, self.T['D'])
        self.assertEqual(self.aloc(self.ana, 7).turno, self.T['N'])
        self.assertFalse(Alocacao.objects.filter(profissional=self.ana, data=self.MES.replace(day=5)).exists())
        self.assertFalse(Alocacao.objects.filter(profissional=self.edu, data=self.MES.replace(day=7)).exists())
        self.assertEqual(Alteracao.objects.filter(motivo__startswith=f'Troca de plantão #{t.pk}').count(), 4)
        self.assertEqual(Lembrete.objects.filter(titulo='Troca de plantão aprovada').count(), 2)

    def test_sem_contrapartida_e_recusa_da_coordenacao(self):
        t = s.pedir_troca(self.aloc(self.ana, 5), self.edu, usuario=self.u_enf)
        s.responder_troca(t, self.u_edu, True)
        s.decidir_troca(t, self.u_coord, False, 'Equipe já reduzida')
        self.assertEqual((t.status, t.resposta), ('recusada', 'Equipe já reduzida'))
        self.assertEqual(self.aloc(self.ana, 5).turno, self.T['D'])  # nada mudou

    def test_regras_do_pedido(self):
        with self.assertRaisesMessage(ErroEscala, 'mesma categoria'):
            s.pedir_troca(self.aloc(self.ana, 5), self.bia)
        with self.assertRaisesMessage(ErroEscala, 'não tem usuário'):
            s.pedir_troca(self.aloc(self.bia, 5), self.caio)
        s.pedir_troca(self.aloc(self.ana, 5), self.edu)
        with self.assertRaisesMessage(ErroEscala, 'em andamento'):
            s.pedir_troca(self.aloc(self.ana, 5), self.edu)
        rascunho = self.escala(s.mes_seguinte(self.MES))
        s.salvar_grade(rascunho, {(self.ana.pk, 3): 'M'}, self.u_coord)
        with self.assertRaisesMessage(ErroEscala, 'publicadas'):
            s.pedir_troca(Alocacao.objects.get(escala=rascunho), self.edu)

    def test_colega_ocupado_no_horario(self):
        s.salvar_grade(self.escala(self.MES, self.uti), {(self.edu.pk, 5): 'M'}, self.u_coord)
        with self.assertRaisesMessage(ErroEscala, 'já está escalado em UTI'):
            s.pedir_troca(self.aloc(self.ana, 5), self.edu)

    def test_escala_mudou_antes_da_aprovacao(self):
        t = s.pedir_troca(self.aloc(self.ana, 5), self.edu, self.aloc(self.edu, 10))
        s.responder_troca(t, self.u_edu, True)
        s.salvar_grade(self.e, {(self.edu.pk, 10): 'M'}, self.u_coord)
        with self.assertRaisesMessage(ErroEscala, 'A escala mudou'):
            s.decidir_troca(t, self.u_coord, True)

    def test_cancelar_e_expirar(self):
        t = s.pedir_troca(self.aloc(self.ana, 5), self.edu)
        with self.assertRaisesMessage(ErroEscala, 'Só quem pediu'):
            s.cancelar_troca(t, self.u_edu)
        s.cancelar_troca(t, self.u_enf)
        self.assertEqual(t.status, 'cancelada')
        t2 = s.pedir_troca(self.aloc(self.ana, 5), self.edu)
        Troca.objects.filter(pk=t2.pk).update(data=timezone.localdate() - timedelta(days=1))
        s.expirar_trocas(self.clinica)
        t2.refresh_from_db()
        self.assertEqual(t2.status, 'expirada')

    def test_fluxo_pelas_telas(self):
        self.entrar(self.u_enf)
        a = self.aloc(self.ana, 5)
        r = self.client.get(reverse('escala:minha'))
        self.assertContains(r, reverse('escala:trocar', args=[a.pk]))
        r = self.client.get(reverse('escala:trocar', args=[a.pk]) + f'?colega={self.edu.pk}')
        self.assertContains(r, 'Edu Rocha')
        self.assertNotContains(r, 'Bia Souza')  # outra categoria
        self.assertContains(r, 'Sem contrapartida')
        r = self.client.post(reverse('escala:trocar', args=[a.pk]),
                             {'colega': self.edu.pk, 'contrapartida': self.aloc(self.edu, 7).pk, 'motivo': 'Curso'})
        self.assertRedirects(r, reverse('escala:minha'))
        t = Troca.objects.get()
        self.assertContains(self.client.get(reverse('escala:minha')), 'Troca em andamento')
        # não dá para pedir troca de plantão alheio
        self.assertEqual(self.client.get(reverse('escala:trocar', args=[self.aloc(self.edu, 10).pk])).status_code,
                         404)
        # quem só visualiza não aprova
        self.client.post(reverse('escala:troca_acao', args=[t.pk]), {'acao': 'aceitar'})
        t.refresh_from_db()
        self.assertEqual(t.status, 'colega')  # Ana não é a colega
        self.entrar(self.u_edu)
        self.client.post(reverse('escala:troca_acao', args=[t.pk]), {'acao': 'aceitar'})
        t.refresh_from_db()
        self.assertEqual(t.status, 'coordenacao')
        self.assertEqual(self.client.post(reverse('escala:troca_acao', args=[t.pk]), {'acao': 'aprovar'}).status_code,
                         403)
        self.entrar(self.u_coord)
        r = self.client.get(reverse('escala:trocas'))
        self.assertContains(r, 'Aguardando a coordenação')
        self.assertContains(r, 'Curso')
        r = self.client.post(reverse('escala:troca_acao', args=[t.pk]),
                             {'acao': 'aprovar', 'voltar': reverse('escala:trocas')})
        self.assertRedirects(r, reverse('escala:trocas'))
        t.refresh_from_db()
        self.assertEqual(t.status, 'aprovada')
        self.assertEqual(self.aloc(self.edu, 5).turno, self.T['D'])
