from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Medico, Paciente
from contas.models import MODULOS, Clinica, Perfil, Usuario, Vinculo

from . import services
from .forms import criar_leitos
from .models import Internacao, Leito, Unidade
from .services import ErroInternacao


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Hospital Teste')
        cls.outra = Clinica.objects.create(nome='Outra')
        admin = Perfil.objects.create(clinica=cls.clinica, nome='Administrador',
                                      permissoes={m: 'editar' for m, _ in MODULOS})
        leitura = Perfil.objects.create(clinica=cls.clinica, nome='Financeiro', permissoes={'internacao': 'ver'})
        sem = Perfil.objects.create(clinica=cls.clinica, nome='Call center', permissoes={'callcenter': 'editar'})
        cls.u = Usuario.objects.create_user('adm', password='x')
        cls.u_ver = Usuario.objects.create_user('fin', password='x')
        cls.u_sem = Usuario.objects.create_user('cc', password='x')
        for u, p in ((cls.u, admin), (cls.u_ver, leitura), (cls.u_sem, sem)):
            Vinculo.objects.create(usuario=u, clinica=cls.clinica, perfil=p)
        cls.medico = Medico.objects.create(clinica=cls.clinica, nome='Dr. Paulo')
        cls.ana = Paciente.objects.create(clinica=cls.clinica, nome='Ana Lima', sexo='F')
        cls.joao = Paciente.objects.create(clinica=cls.clinica, nome='João Reis', sexo='M')
        cls.enf = Unidade.objects.create(clinica=cls.clinica, nome='Enfermaria 2º andar')
        cls.uti = Unidade.objects.create(clinica=cls.clinica, nome='UTI', tipo='uti')
        criar_leitos(cls.enf, 3, '2')
        criar_leitos(cls.uti, 2, 'UTI', 'uti')

    def leito(self, codigo):
        return Leito.objects.get(clinica=self.clinica, codigo=codigo)

    def entrar(self, u=None):
        self.client.force_login(u or self.u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def nova(self, paciente=None, leito='2-01', quando=None):
        i = Internacao(clinica=self.clinica, paciente=paciente or self.ana, medico=self.medico,
                       motivo='Pneumonia', data_admissao=quando or timezone.now())
        return services.internar(i, self.leito(leito), self.u)


class FluxoTests(Base):
    def test_criar_leitos_em_lote(self):
        self.assertEqual(list(self.enf.leitos.values_list('codigo', flat=True)), ['2-01', '2-02', '2-03'])
        criar_leitos(self.enf, 2, '2')
        self.assertEqual(self.enf.leitos.count(), 5)
        self.assertTrue(Leito.objects.filter(unidade=self.enf, codigo='2-05').exists())

    def test_internar_ocupa_leito_e_numera(self):
        i = self.nova()
        self.assertEqual((i.numero, i.status), (1, 'ativa'))
        self.assertEqual(self.leito('2-01').status, 'ocupado')
        self.assertEqual(i.movimentacoes.get().tipo, 'admissao')
        self.assertEqual(self.nova(self.joao, '2-02').numero, 2)

    def test_nao_interna_duas_vezes_nem_em_leito_ocupado(self):
        self.nova()
        with self.assertRaisesMessage(ErroInternacao, 'já está internado'):
            self.nova(leito='2-02')
        with self.assertRaisesMessage(ErroInternacao, 'não está livre'):
            self.nova(self.joao, '2-01')

    def test_restricao_de_sexo_e_reserva(self):
        lt = self.leito('2-03')
        lt.sexo = 'M'
        lt.save()
        with self.assertRaisesMessage(ErroInternacao, 'masculino'):
            self.nova(self.ana, '2-03')
        services.reservar(self.leito('2-02'), self.joao)
        with self.assertRaisesMessage(ErroInternacao, 'reservado para'):
            self.nova(self.ana, '2-02')
        i = self.nova(self.joao, '2-02')
        lt = self.leito('2-02')
        self.assertEqual((lt.status, lt.reservado_para), ('ocupado', None))
        self.assertEqual(i.leito, lt)

    def test_transferencia_e_alta_liberam_leitos(self):
        i = self.nova()
        services.transferir(i, self.leito('UTI-01'), self.u, 'Piora clínica')
        self.assertEqual(self.leito('2-01').status, 'higienizacao')
        self.assertEqual(self.leito('UTI-01').status, 'ocupado')
        services.dar_alta(i, 'melhorado', self.u, resumo='Boa evolução')
        i.refresh_from_db()
        self.assertEqual((i.status, i.tipo_saida), ('encerrada', 'melhorado'))
        self.assertEqual(self.leito('UTI-01').status, 'higienizacao')
        self.assertEqual(list(i.movimentacoes.values_list('tipo', flat=True)), ['admissao', 'transferencia', 'alta'])
        services.liberar(self.leito('UTI-01'))
        self.assertEqual(self.leito('UTI-01').status, 'livre')
        with self.assertRaises(ErroInternacao):
            services.dar_alta(i, 'curado', self.u)

    def test_alta_valida_datas_e_transferencia_externa(self):
        i = self.nova(quando=timezone.now() - timedelta(days=2))
        with self.assertRaisesMessage(ErroInternacao, 'anterior'):
            services.dar_alta(i, 'curado', self.u, data=timezone.now() - timedelta(days=3))
        with self.assertRaisesMessage(ErroInternacao, 'futuro'):
            services.dar_alta(i, 'curado', self.u, data=timezone.now() + timedelta(days=1))
        with self.assertRaisesMessage(ErroInternacao, 'hospital de destino'):
            services.dar_alta(i, 'transferencia', self.u)
        services.dar_alta(i, 'obito', self.u, higienizar=False)
        self.assertEqual(self.leito('2-01').status, 'livre')

    def test_bloqueio_nao_afeta_leito_ocupado(self):
        self.nova()
        with self.assertRaisesMessage(ErroInternacao, 'ocupado'):
            services.bloquear(self.leito('2-01'), 'manutencao', 'Cama quebrada')
        with self.assertRaisesMessage(ErroInternacao, 'ocupado'):
            services.liberar(self.leito('2-01'))
        services.bloquear(self.leito('2-02'), 'manutencao', 'Cama quebrada')
        self.assertEqual(self.leito('2-02').status, 'manutencao')


class IndicadoresTests(Base):
    def test_pacientes_dia_ocupacao_permanencia_e_mortalidade(self):
        hoje = timezone.localdate()
        ini = hoje - timedelta(days=9)  # 10 dias; 5 leitos operacionais -> 50 leitos-dia
        agora = timezone.localtime()
        a = self.nova(quando=agora - timedelta(days=4))       # 4 noites até hoje
        services.dar_alta(a, 'melhorado', self.u, data=agora)
        b = self.nova(self.joao, '2-02', agora - timedelta(days=2))
        services.transferir(b, self.leito('UTI-01'), self.u, data=agora - timedelta(days=1))
        services.dar_alta(b, 'obito', self.u, data=agora)
        r = services.indicadores(self.clinica, ini, hoje)
        t = r['total']
        self.assertEqual((t['leitos'], t['leitos_dia']), (5, 50))
        self.assertEqual(t['pacientes_dia'], 6)
        self.assertEqual(t['ocupacao'], 12.0)
        self.assertEqual((t['admissoes'], t['saidas'], t['obitos']), (2, 2, 1))
        self.assertEqual(t['permanencia'], 3.0)     # (4 + 2) / 2
        self.assertEqual(t['mortalidade'], 50.0)
        por = {x['unidade'].nome: x for x in r['unidades']}
        self.assertEqual(por['UTI']['pacientes_dia'], 1)
        self.assertEqual(por['UTI']['obitos'], 1)
        self.assertEqual(por['Enfermaria 2º andar']['pacientes_dia'], 5)

    def test_leito_em_manutencao_sai_dos_leitos_dia(self):
        services.bloquear(self.leito('2-03'), 'bloqueado', 'Reforma')
        hoje = timezone.localdate()
        self.assertEqual(services.indicadores(self.clinica, hoje, hoje)['total']['leitos'], 4)


class TelasTests(Base):
    def test_mapa_internar_transferir_alta(self):
        self.entrar()
        r = self.client.get(reverse('internacao:mapa'))
        self.assertContains(r, 'Enfermaria 2º andar')
        self.assertContains(r, '2-01')
        lt = self.leito('2-01')
        r = self.client.post(reverse('internacao:internar'), {
            'paciente': self.ana.pk, 'leito': lt.pk, 'medico': self.medico.pk,
            'data_admissao': timezone.localtime().strftime('%Y-%m-%dT%H:%M'), 'carater': 'urgencia',
            'tipo': 'clinica', 'origem': 'pronto_socorro', 'motivo': 'Pneumonia'})
        i = Internacao.objects.get()
        self.assertRedirects(r, reverse('internacao:detalhe', args=[i.pk]))
        self.assertContains(self.client.get(reverse('internacao:mapa')), 'Ana Lima')
        self.assertContains(self.client.get(reverse('internacao:internados')), 'Ana Lima')
        self.client.post(reverse('internacao:transferir', args=[i.pk]),
                         {'leito': self.leito('UTI-01').pk, 'higienizar': 'on'})
        i.refresh_from_db()
        self.assertEqual(i.leito.codigo, 'UTI-01')
        self.client.post(reverse('internacao:alta', args=[i.pk]), {'tipo_saida': 'curado', 'resumo': 'Ok'})
        i.refresh_from_db()
        self.assertEqual(i.status, 'encerrada')
        r = self.client.get(reverse('internacao:imprimir', args=[i.pk]))
        self.assertContains(r, 'RESUMO DE INTERNAÇÃO')
        self.assertContains(self.client.get(reverse('internacao:indicadores')), 'Taxa de ocupação')

    def test_situacao_do_leito_pelo_mapa(self):
        self.entrar()
        lt = self.leito('2-02')
        self.client.post(reverse('internacao:leito_situacao', args=[lt.pk]),
                         {'acao': 'bloquear', 'status': 'manutencao', 'motivo': 'Troca de colchão'})
        self.assertEqual(self.leito('2-02').status, 'manutencao')
        self.client.post(reverse('internacao:leito_situacao', args=[lt.pk]), {'acao': 'liberar'})
        self.assertEqual(self.leito('2-02').status, 'livre')

    def test_internar_sem_leito_livre_mostra_erro(self):
        self.entrar()
        self.nova()
        r = self.client.post(reverse('internacao:internar'), {
            'paciente': self.joao.pk, 'leito': self.leito('2-01').pk, 'medico': self.medico.pk,
            'data_admissao': timezone.localtime().strftime('%Y-%m-%dT%H:%M'), 'carater': 'eletiva',
            'tipo': 'clinica', 'origem': 'ambulatorio', 'motivo': 'x'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Internacao.objects.count(), 1)

    def test_permissoes(self):
        self.entrar(self.u_ver)
        self.assertEqual(self.client.get(reverse('internacao:mapa')).status_code, 200)
        self.assertNotContains(self.client.get(reverse('internacao:mapa')), 'Internar paciente')
        self.assertEqual(self.client.get(reverse('internacao:internar')).status_code, 403)
        lt = self.leito('2-01')
        self.assertEqual(self.client.post(reverse('internacao:leito_situacao', args=[lt.pk]),
                                          {'acao': 'liberar'}).status_code, 403)
        self.entrar(self.u_sem)
        self.assertEqual(self.client.get(reverse('internacao:mapa')).status_code, 403)

    def test_isolamento_entre_clinicas(self):
        i = self.nova()
        outro = Usuario.objects.create_user('x2', password='x')
        p = Perfil.objects.create(clinica=self.outra, nome='Adm', permissoes={m: 'editar' for m, _ in MODULOS})
        Vinculo.objects.create(usuario=outro, clinica=self.outra, perfil=p)
        self.client.force_login(outro)
        s = self.client.session
        s['clinica_id'] = self.outra.pk
        s.save()
        self.assertEqual(self.client.get(reverse('internacao:detalhe', args=[i.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse('internacao:mapa')), 'Ana Lima')

    def test_cadastro_de_unidade_cria_leitos(self):
        self.entrar()
        self.client.post(reverse('internacao:unidade_novo'), {
            'nome': 'Apartamentos', 'tipo': 'apartamento', 'ordem': 3, 'ativo': 'on', 'criar_leitos': 4,
            'prefixo': '3', 'acomodacao': 'apartamento'})
        u = Unidade.objects.get(nome='Apartamentos')
        self.assertEqual(u.leitos.filter(acomodacao='apartamento').count(), 4)

    def test_menu(self):
        self.entrar()
        r = self.client.get(reverse('internacao:mapa'))
        self.assertContains(r, 'Mapa de leitos')
        self.assertContains(r, reverse('internacao:leito_list'))


# ====================================================================== prescrição e checagem
from datetime import datetime, time  # noqa: E402

from . import prescricao as rx  # noqa: E402
from .models import Dose, ItemPrescrito, Prescricao  # noqa: E402


def local(*a):
    return timezone.make_aware(datetime(*a))


class AprazamentoTests(TestCase):
    def horarios(self, inicio, horas=24, **kw):
        it = ItemPrescrito(**kw)
        return [timezone.localtime(h).strftime('%d %H:%M') for h in aprazar_(it, inicio, horas)]

    def test_intervalos_horarios_e_dose_unica(self):
        ini = local(2026, 12, 3, 7, 30)
        self.assertEqual(self.horarios(ini, frequencia='h8'), ['03 08:00', '03 16:00', '04 00:00'])
        self.assertEqual(self.horarios(ini, frequencia='h6', primeiro_horario=time(12)),
                         ['03 12:00', '03 18:00', '04 00:00', '04 06:00'])
        self.assertEqual(self.horarios(local(2026, 12, 3, 5), frequencia='h6', primeiro_horario=time(12)),
                         ['03 06:00', '03 12:00', '03 18:00', '04 00:00'])
        self.assertEqual(self.horarios(ini, frequencia='horarios', horarios='08:00, 20h, 6'),
                         ['03 08:00', '03 20:00', '04 06:00'])
        self.assertEqual(self.horarios(ini, frequencia='unica'), ['03 07:30'])
        self.assertEqual(self.horarios(ini, frequencia='sn'), [])
        self.assertEqual(self.horarios(local(2026, 12, 3, 9), frequencia='h24', primeiro_horario=time(8)),
                         ['04 08:00'])

    def test_horario_invalido(self):
        with self.assertRaises(ErroInternacao):
            rx.ler_horarios('25:00')


def aprazar_(item, inicio, horas):
    return rx.aprazar(item, inicio, inicio + timedelta(hours=horas))


class PrescricaoBase(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.u_med = Usuario.objects.create_user('drpaulo', password='x')
        perfil = Perfil.objects.create(clinica=cls.clinica, nome='Médico',
                                       permissoes={'internacao': 'editar', 'consultorio': 'editar'})
        Vinculo.objects.create(usuario=cls.u_med, clinica=cls.clinica, perfil=perfil)
        Medico.objects.filter(pk=cls.medico.pk).update(usuario=cls.u_med)
        cls.u_enf = Usuario.objects.create_user('enf', password='x')
        enf = Perfil.objects.create(clinica=cls.clinica, nome='Enfermagem', permissoes={'internacao': 'editar'})
        Vinculo.objects.create(usuario=cls.u_enf, clinica=cls.clinica, perfil=enf)

    def setUp(self):
        self.i = self.nova(quando=timezone.now() - timedelta(days=1))

    def prescrever(self, itens=None, inicio=None, horas=24):
        itens = itens or [
            {'tipo': 'medicamento', 'descricao': 'Ceftriaxona', 'dose': '1 g', 'via': 'EV', 'frequencia': 'h12'},
            {'tipo': 'medicamento', 'descricao': 'Dipirona', 'dose': '1 g', 'via': 'EV', 'frequencia': 'sn'},
            {'tipo': 'dieta', 'descricao': 'Dieta branda', 'frequencia': 'continuo'},
        ]
        return rx.prescrever(self.i, self.medico, self.u_med, itens, 'Cabeceira 30°', inicio, horas)


class PrescricaoTests(PrescricaoBase):
    def test_emite_e_apraza(self):
        p = self.prescrever()
        self.assertEqual(p.itens.count(), 3)
        self.assertEqual(Dose.objects.filter(item__prescricao=p).count(), 2)  # 12/12h em 24h; SN e dieta sem horário
        self.assertTrue(p.vigente)

    def test_validacoes(self):
        with self.assertRaisesMessage(ErroInternacao, 'informe a dose'):
            self.prescrever([{'tipo': 'medicamento', 'descricao': 'Ceftriaxona', 'via': 'EV', 'frequencia': 'h12'}])
        with self.assertRaisesMessage(ErroInternacao, 'ao menos um item'):
            self.prescrever([{'tipo': 'medicamento', 'descricao': ''}])
        with self.assertRaisesMessage(ErroInternacao, 'horários'):
            self.prescrever([{'tipo': 'cuidado', 'descricao': 'Glicemia capilar', 'frequencia': 'horarios'}])
        services.dar_alta(self.i, 'melhorado', self.u)
        with self.assertRaisesMessage(ErroInternacao, 'encerrada'):
            self.prescrever()

    def test_nova_prescricao_substitui_e_suspende_horarios_seguintes(self):
        p1 = self.prescrever(inicio=timezone.now() - timedelta(minutes=50))
        futuras = Dose.objects.filter(item__prescricao=p1, horario__gte=timezone.now()).count()
        self.assertGreater(futuras, 0)
        p2 = self.prescrever()
        p1.refresh_from_db()
        self.assertEqual(p1.status, 'substituida')
        self.assertEqual(Dose.objects.filter(item__prescricao=p1, horario__gte=p2.inicio, status='pendente').count(), 0)
        self.assertEqual(rx.vigente(self.i), p2)
        self.assertEqual([x['texto'] for x in rx.itens_para_renovar(p2)], ['Ceftriaxona', 'Dipirona', 'Dieta branda'])

    def test_checagem_desfazer_e_regras(self):
        p = self.prescrever()
        d = Dose.objects.filter(item__prescricao=p).order_by('horario').first()
        rx.checar(d, self.u_enf, 'administrado', observacao='Sem intercorrências')
        d.refresh_from_db()
        self.assertEqual((d.status, d.usuario), ('administrado', self.u_enf))
        with self.assertRaisesMessage(ErroInternacao, 'já está'):
            rx.checar(d, self.u_enf, 'administrado')
        with self.assertRaisesMessage(ErroInternacao, 'Só quem checou'):
            rx.desfazer(d, self.u)
        rx.desfazer(d, self.u_enf)
        d.refresh_from_db()
        self.assertEqual(d.status, 'pendente')
        with self.assertRaisesMessage(ErroInternacao, 'motivo'):
            rx.checar(d, self.u_enf, 'nao_administrado')
        rx.checar(d, self.u_enf, 'nao_administrado', motivo='recusa')
        ultima = Dose.objects.filter(item__prescricao=p).order_by('horario').last()
        with self.assertRaisesMessage(ErroInternacao, 'Ainda não é o horário'):
            rx.checar(ultima, self.u_enf, 'administrado')

    def test_suspender_item_e_dose_sn(self):
        p = self.prescrever()
        cef, dip = p.itens.get(descricao='Ceftriaxona'), p.itens.get(descricao='Dipirona')
        rx.suspender_item(cef, self.u_med, 'Troca de antibiótico')
        self.assertFalse(cef.doses.filter(status='pendente').exists())
        rx.registrar_sn(dip, self.u_enf, 'Febre 38,6')
        self.assertEqual(dip.doses.get().status, 'administrado')
        with self.assertRaisesMessage(ErroInternacao, 'se necessário'):
            rx.registrar_sn(cef, self.u_enf)

    def test_alta_encerra_prescricao(self):
        p = self.prescrever()
        services.dar_alta(self.i, 'melhorado', self.u)
        p.refresh_from_db()
        self.assertEqual(p.status, 'encerrada')
        self.assertFalse(Dose.objects.filter(item__prescricao=p, status='pendente',
                                             horario__gte=self.i.data_saida).exists())


class PrescricaoTelasTests(PrescricaoBase):
    def dados(self, **extra):
        d = {'tipo': ['medicamento', 'cuidado'], 'med_id': ['', ''], 'med_txt': ['Ceftriaxona', 'Sinais vitais'],
             'dose': ['1 g', ''], 'via': ['EV', ''], 'frequencia': ['h12', 'h6'], 'primeiro_horario': ['', ''],
             'horarios': ['', ''], 'observacao': ['Diluir em 100 mL SF 0,9%', ''], 'horas': '24',
             'observacoes': 'Cabeceira 30°'}
        d.update(extra)
        return d

    def test_so_medico_prescreve(self):
        self.entrar(self.u_enf)
        r = self.client.post(reverse('internacao:prescrever', args=[self.i.pk]), self.dados())
        self.assertRedirects(r, reverse('internacao:detalhe', args=[self.i.pk]))
        self.assertFalse(Prescricao.objects.exists())

    def test_medico_prescreve_e_enfermagem_checa(self):
        self.entrar(self.u_med)
        r = self.client.get(reverse('internacao:prescrever', args=[self.i.pk]))
        self.assertContains(r, 'Emitir prescrição')
        r = self.client.post(reverse('internacao:prescrever', args=[self.i.pk]), self.dados())
        self.assertRedirects(r, reverse('internacao:checagem', args=[self.i.pk]))
        p = Prescricao.objects.get()
        self.assertEqual(p.itens.count(), 2)
        self.assertEqual(p.itens.first().observacao, 'Diluir em 100 mL SF 0,9%')
        # renovar já vem preenchido
        self.assertContains(self.client.get(reverse('internacao:prescrever', args=[self.i.pk])), 'Ceftriaxona')
        self.entrar(self.u_enf)
        r = self.client.get(reverse('internacao:checagem', args=[self.i.pk]))
        self.assertContains(r, 'Ceftriaxona')
        self.assertNotContains(r, 'Renovar / alterar prescrição')
        d = Dose.objects.filter(item__prescricao=p).order_by('horario').first()
        self.client.post(reverse('internacao:dose_checar', args=[d.pk]), {'acao': 'administrado', 'hora': ''})
        d.refresh_from_db()
        self.assertEqual(d.status, 'administrado')
        self.assertContains(self.client.get(reverse('internacao:medicacao')), 'Checagem de medicação')
        r = self.client.get(reverse('internacao:prescricao_imprimir', args=[p.pk]))
        self.assertContains(r, 'PRESCRIÇÃO MÉDICA')

    def test_erro_no_formulario_mantem_os_itens(self):
        self.entrar(self.u_med)
        r = self.client.post(reverse('internacao:prescrever', args=[self.i.pk]), self.dados(dose=['', '']))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'informe a dose')
        self.assertContains(r, 'Diluir em 100 mL')

    def test_painel_mostra_atrasados_e_leitura_nao_checa(self):
        p = self.prescrever(inicio=timezone.now() - timedelta(minutes=55))
        Dose.objects.filter(item__prescricao=p).update(horario=timezone.now() - timedelta(hours=2))
        self.entrar(self.u_ver)
        r = self.client.get(reverse('internacao:medicacao'))
        self.assertContains(r, 'Ceftriaxona')
        self.assertEqual(r.context['atrasadas'], 2)
        d = Dose.objects.filter(item__prescricao=p).first()
        self.assertEqual(self.client.post(reverse('internacao:dose_checar', args=[d.pk]),
                                          {'acao': 'administrado'}).status_code, 403)
        self.assertContains(self.client.get(reverse('internacao:mapa')), 'medicação atrasada')
