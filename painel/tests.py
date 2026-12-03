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
