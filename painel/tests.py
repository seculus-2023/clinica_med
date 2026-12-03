import gzip
import io
import shutil
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase


class BackupBancoCommandTests(SimpleTestCase):
    """Comando backup_banco: grava o .sql.gz, apaga os antigos e acusa pg_dump ausente."""

    def setUp(self):
        self.pasta = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.pasta, ignore_errors=True)

    def _pg_dump_falso(self, conteudo=b"-- dump", codigo=0):
        processo = MagicMock()
        processo.stdout = io.BytesIO(conteudo)
        processo.wait.return_value = codigo
        return processo

    def test_gera_backup_compactado_e_mantem_so_os_mais_recentes(self):
        for antigo in ["medseculus_20200101_000000.sql.gz", "medseculus_20200102_000000.sql.gz"]:
            (self.pasta / antigo).write_bytes(b"")
        with patch("painel.management.commands.backup_banco.subprocess.Popen", return_value=self._pg_dump_falso()):
            call_command("backup_banco", "--pasta", str(self.pasta), "--manter", "2", stdout=StringIO())

        arquivos = sorted(p.name for p in self.pasta.iterdir())
        self.assertEqual(len(arquivos), 2)
        self.assertNotIn("medseculus_20200101_000000.sql.gz", arquivos)
        with gzip.open(self.pasta / arquivos[-1]) as arquivo:
            self.assertEqual(arquivo.read(), b"-- dump")

    def test_falha_do_pg_dump_nao_deixa_arquivo(self):
        with patch("painel.management.commands.backup_banco.subprocess.Popen",
                   return_value=self._pg_dump_falso(codigo=1)):
            with self.assertRaises(CommandError):
                call_command("backup_banco", "--pasta", str(self.pasta), stdout=StringIO())
        self.assertEqual(list(self.pasta.iterdir()), [])

    def test_pg_dump_ausente_explica_como_resolver(self):
        with patch("painel.management.commands.backup_banco.subprocess.Popen", side_effect=FileNotFoundError):
            with self.assertRaisesMessage(CommandError, "PG_DUMP"):
                call_command("backup_banco", "--pasta", str(self.pasta), stdout=StringIO())


class RestaurarBancoCommandTests(SimpleTestCase):
    """Comando restaurar_banco: manda o backup mais recente ao psql, pede confirmação e acusa falhas."""

    def setUp(self):
        self.pasta = Path(tempfile.mkdtemp())
        for nome, conteudo in [("medseculus_20200101_000000.sql.gz", b"-- antigo"),
                               ("medseculus_20200102_000000.sql.gz", b"-- recente")]:
            with gzip.open(self.pasta / nome, "wb") as arquivo:
                arquivo.write(conteudo)

    def tearDown(self):
        shutil.rmtree(self.pasta, ignore_errors=True)

    def _psql_falso(self, codigo=0):
        processo = MagicMock()
        processo.stdin = io.BytesIO()
        processo.stdin.close = lambda: None  # mantém o conteúdo legível no teste
        processo.wait.return_value = codigo
        return processo

    def test_restaura_o_mais_recente_limpando_o_schema(self):
        psql = self._psql_falso()
        with patch("painel.management.commands.restaurar_banco.subprocess.Popen", return_value=psql) as popen:
            call_command("restaurar_banco", "--pasta", str(self.pasta), "--sim", stdout=StringIO())
        enviado = psql.stdin.getvalue()
        self.assertTrue(enviado.startswith(b"DROP SCHEMA IF EXISTS public CASCADE;"))
        self.assertTrue(enviado.endswith(b"-- recente"))
        self.assertIn("--single-transaction", popen.call_args.args[0])

    def test_sem_confirmacao_nao_chama_o_psql(self):
        with patch("painel.management.commands.restaurar_banco.subprocess.Popen") as popen, \
                patch("builtins.input", return_value="nao"):
            with self.assertRaises(CommandError):
                call_command("restaurar_banco", "--pasta", str(self.pasta), stdout=StringIO())
        popen.assert_not_called()

    def test_falha_do_psql_vira_erro(self):
        with patch("painel.management.commands.restaurar_banco.subprocess.Popen",
                   return_value=self._psql_falso(codigo=3)):
            with self.assertRaises(CommandError):
                call_command("restaurar_banco", "--pasta", str(self.pasta), "--sim", stdout=StringIO())

    def test_psql_ausente_explica_como_resolver(self):
        with patch("painel.management.commands.restaurar_banco.subprocess.Popen", side_effect=FileNotFoundError):
            with self.assertRaisesMessage(CommandError, "PG_PSQL"):
                call_command("restaurar_banco", "--pasta", str(self.pasta), "--sim", stdout=StringIO())


# ---------------------------------------------------------------- relatórios
from datetime import timedelta  # noqa: E402
from decimal import Decimal as D  # noqa: E402

from django.test import TestCase  # noqa: E402
from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402

from cadastros.models import Medicamento, Medico, Paciente  # noqa: E402
from contas.models import MODULOS, Clinica, Perfil, Usuario, Vinculo  # noqa: E402
from painel.relatorios import RELATORIOS  # noqa: E402


class RelatoriosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Hospital Teste')
        tudo = Perfil.objects.create(clinica=cls.clinica, nome='Diretoria',
                                     permissoes={m: 'editar' for m, _ in MODULOS})
        cls.u = Usuario.objects.create_user('diretor', password='x')
        Vinculo.objects.create(usuario=cls.u, clinica=cls.clinica, perfil=tudo)
        fin = Perfil.objects.create(clinica=cls.clinica, nome='Financeiro',
                                    permissoes={'financeiro': 'ver', 'relatorios': 'ver'})
        cls.u_fin = Usuario.objects.create_user('fin', password='x')
        Vinculo.objects.create(usuario=cls.u_fin, clinica=cls.clinica, perfil=fin)
        cls.medico = Medico.objects.create(clinica=cls.clinica, nome='Dr. Paulo')
        cls.ana = Paciente.objects.create(clinica=cls.clinica, nome='Ana Lima', cpf='111.222.333-44')
        cls.bia = Paciente.objects.create(clinica=cls.clinica, nome='Bia Reis')
        cls.caio = Paciente.objects.create(clinica=cls.clinica, nome='Caio Melo')

    def entrar(self, u=None):
        self.client.force_login(u or self.u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def gerar(self, tipo, de=None, ate=None):
        hoje = timezone.localdate()
        r = self.client.get(reverse('painel:relatorios'), {'tipo': tipo, 'de': str(de or hoje - timedelta(days=10)),
                                                           'ate': str(ate or hoje)})
        self.assertEqual(r.status_code, 200)
        return r.context

    def test_central_agrupa_e_todos_os_relatorios_abrem_em_html_e_excel(self):
        self.entrar()
        r = self.client.get(reverse('painel:relatorios'))
        self.assertContains(r, 'Internação')
        self.assertContains(r, 'Farmácia e estoque')
        for codigo, *_ in RELATORIOS:
            with self.subTest(codigo):
                self.assertIsNotNone(self.gerar(codigo).get('info'))
                x = self.client.get(reverse('painel:relatorios'), {'tipo': codigo, 'formato': 'xlsx'})
                self.assertEqual(x.status_code, 200)

    def test_indicadores_hospitalares(self):
        from internacao import services
        from internacao.forms import criar_leitos
        from internacao.models import Internacao, Leito, Unidade
        enf = Unidade.objects.create(clinica=self.clinica, nome='Enfermaria')
        criar_leitos(enf, 5, '2')
        agora = timezone.now()

        def internar(pac, leito, dias_atras):
            i = Internacao(clinica=self.clinica, paciente=pac, medico=self.medico, motivo='x',
                           data_admissao=agora - timedelta(days=dias_atras))
            return services.internar(i, Leito.objects.get(clinica=self.clinica, codigo=leito), self.u)

        services.dar_alta(internar(self.ana, '2-01', 4), 'melhorado', self.u)
        services.dar_alta(internar(self.bia, '2-02', 2), 'obito', self.u)
        internar(self.caio, '2-03', 1)

        self.entrar()
        ind = dict(self.gerar('indicadores_hospitalares')['linhas'])
        self.assertEqual(ind['Leitos operacionais (hoje)'], 5)
        self.assertEqual(ind['Admissões no período'], 3)
        self.assertEqual(ind['Saídas no período (altas, transferências e óbitos)'], 2)
        self.assertEqual(ind['Pacientes-dia'], 8)  # 4 + 2 + 2 (internado ontem, ainda no leito)
        self.assertEqual(ind['Leitos-dia'], 55)  # 5 leitos x 11 dias
        self.assertEqual(ind['Taxa de ocupação'], '14.5%')
        self.assertEqual(ind['Média de permanência (dias)'], '3,0')
        self.assertEqual(ind['Taxa de mortalidade hospitalar'], '50.0% (1)')
        self.assertEqual(len(self.gerar('internacoes')['linhas']), 3)

    def test_farmacia_consumo_abc_e_livro_de_controlados(self):
        from estoque.models import MovimentoEstoque, Produto
        from farmacia import services
        amox = Produto.objects.create(clinica=self.clinica, nome='Amoxicilina', categoria='medicamento', unidade='cáps',
                                      medicamento=Medicamento.objects.create(clinica=self.clinica, nome='Amoxicilina'))
        clona = Produto.objects.create(
            clinica=self.clinica, nome='Clonazepam', categoria='medicamento', unidade='comp',
            medicamento=Medicamento.objects.create(clinica=self.clinica, nome='Clonazepam', controlado=True))
        for p in (amox, clona):
            MovimentoEstoque.objects.create(clinica=self.clinica, produto=p, tipo='entrada', quantidade=30)
        services.dispensar(self.clinica, self.u, self.ana, [
            {'produto': amox, 'quantidade': D('10'), 'valor_unitario': D('2.00')},
            {'produto': clona, 'quantidade': D('2'), 'valor_unitario': D('1.00')}],
            receita_numero='R-77', medico=self.medico)

        self.entrar()
        self.assertEqual(len(self.gerar('dispensacoes')['linhas']), 1)
        abc = self.gerar('medicamentos_dispensados')['linhas']
        self.assertEqual([l[0] for l in abc], ['Amoxicilina', 'Clonazepam'])  # maior valor primeiro
        self.assertEqual(abc[0][-1], 'A')
        livro = self.gerar('controlados')['linhas']
        self.assertEqual(livro[0][0], 'CLONAZEPAM')
        self.assertTrue(all('Amoxicilina' not in l[0] for l in livro))  # só controlados
        self.assertEqual(livro[-1][3:6], ['30', '2', '28'])  # entradas, saídas, saldo final
        self.assertIn('R-77', [l for l in livro if l[2] == 'Dispensação a paciente'][0][7])

    def test_glosas_por_operadora(self):
        from convenios.models import GuiaTISS, Operadora
        op = Operadora.objects.create(clinica=self.clinica, nome='Saúde Mais')
        base = dict(clinica=self.clinica, paciente=self.ana, medico=self.medico, operadora=op, carteirinha='1', codigo_procedimento='10101012',
                    descricao_procedimento='Consulta', valor_unitario=D('100'))
        GuiaTISS.objects.create(numero_guia='1', status='paga', valor_pago=D('100'), **base)
        GuiaTISS.objects.create(numero_guia='2', status='glosa_parcial', valor_pago=D('60'), **base)
        GuiaTISS.objects.create(numero_guia='3', status='aberta', **base)
        GuiaTISS.objects.create(numero_guia='4', status='cancelada', **base)

        self.entrar()
        linha = self.gerar('glosas')['linhas'][0]
        self.assertEqual(linha[:2], ['Saúde Mais', 3])
        self.assertEqual(linha[6:], ['20.0%', 1])  # 40 glosados de 200 faturados
        self.assertEqual(len(self.gerar('guias_tiss')['linhas']), 4)

    def test_horas_e_faltas_da_enfermagem(self):
        from escala import services as s
        from escala.models import Alocacao, Profissional, Setor, Turno
        s.garantir_turnos(self.clinica)
        turno = Turno.objects.filter(clinica=self.clinica).first()
        setor = Setor.objects.create(clinica=self.clinica, nome='Clínica médica')
        ana = Profissional.objects.create(clinica=self.clinica, nome='Ana Enf', categoria='enfermeiro', setor=setor)
        hoje = timezone.localdate()
        escala = s.obter_escala(setor, hoje.replace(day=1), self.u)
        Alocacao.objects.create(escala=escala, profissional=ana, data=hoje.replace(day=1), turno=turno)
        Alocacao.objects.create(escala=escala, profissional=ana, data=hoje, turno=turno, falta=True)

        self.entrar()
        horas = self.gerar('horas_enfermagem', de=hoje.replace(day=1))['linhas']
        self.assertEqual(horas[0][0], 'Ana Enf')
        self.assertEqual((horas[0][3], horas[0][8]), (1, 1))  # 1 plantão, 1 falta
        faltas = self.gerar('faltas_enfermagem', de=hoje.replace(day=1))['linhas']
        self.assertEqual([l[5] for l in faltas], ['Falta'])

    def test_permissoes_por_area(self):
        self.entrar(self.u_fin)
        disponiveis = [r[0] for r in self.client.get(reverse('painel:relatorios')).context['relatorios']]
        self.assertIn('financeiro', disponiveis)
        self.assertNotIn('internacoes', disponiveis)
        self.assertNotIn('diagnosticos', disponiveis)
        r = self.client.get(reverse('painel:relatorios'), {'tipo': 'diagnosticos'})
        self.assertIsNone(r.context.get('info'))
        areas = [l[0] for l in self.gerar('visao_geral')['linhas'] if l[0].isupper()]
        self.assertEqual(areas, ['FINANCEIRO'])


class BotaoAppMedicoTests(TestCase):
    """Dashboard: o botão "Instalar app do médico" aparece só para quem está vinculado a um médico."""

    @classmethod
    def setUpTestData(cls):
        cls.clinica = Clinica.objects.create(nome='Clínica')
        perfil = Perfil.objects.create(clinica=cls.clinica, nome='Geral',
                                       permissoes={'dashboard': 'ver', 'agenda': 'ver'})
        cls.doutor = Usuario.objects.create_user('doutor', password='x')
        cls.recepcao = Usuario.objects.create_user('recepcao', password='x')
        for u in (cls.doutor, cls.recepcao):
            Vinculo.objects.create(usuario=u, clinica=cls.clinica, perfil=perfil)
        Medico.objects.create(clinica=cls.clinica, nome='Dra. Ana', usuario=cls.doutor)

    def entrar(self, u):
        self.client.force_login(u)
        s = self.client.session
        s['clinica_id'] = self.clinica.pk
        s.save()

    def test_medico_ve_o_botao_e_o_app_abre_com_o_aviso_de_instalacao(self):
        self.entrar(self.doutor)
        r = self.client.get(reverse('painel:dashboard'))
        self.assertContains(r, 'Instalar app do médico')
        self.assertContains(r, reverse('areamedica:agenda') + '?instalar=1')
        r = self.client.get(reverse('areamedica:agenda') + '?instalar=1')
        self.assertContains(r, 'Instale o app do médico')
        self.assertNotContains(self.client.get(reverse('areamedica:agenda')), 'Instale o app do médico')

    def test_quem_nao_e_medico_nao_ve_o_botao(self):
        self.entrar(self.recepcao)
        self.assertNotContains(self.client.get(reverse('painel:dashboard')), 'Instalar app do médico')
