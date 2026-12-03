@echo off
title MedSeculus - Backup do banco de dados
rem roda a partir da raiz do projeto (este arquivo fica na pasta Backup)
cd /d "%~dp0.."
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

rem Gera um backup compactado do banco nesta mesma pasta (Backup) e apaga
rem os antigos, mantendo os BACKUP_MANTER (.env, padrao 14) mais recentes.
rem Para restaurar, use restore.bat.
rem Para rodar todo dia sozinho: Agendador de Tarefas do Windows > Criar
rem Tarefa Basica > Diariamente > Iniciar um programa > este arquivo.
rem Se o pg_dump nao estiver no PATH, informe o caminho em PG_DUMP no .env
rem (ex: PG_DUMP=C:\Program Files\PostgreSQL\17\bin\pg_dump.exe).

"%PY%" manage.py backup_banco --pasta "%~dp0."
if errorlevel 1 (
    echo.
    echo FALHA no backup - veja a mensagem acima.
    exit /b 1
)
