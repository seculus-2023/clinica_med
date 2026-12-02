from django.contrib import admin

from .models import ChecklistItem, ItemComposicao, Locacao, LocacaoEquipamento


class EquipamentoInline(admin.TabularInline):
    model = LocacaoEquipamento
    extra = 0


class ChecklistInline(admin.TabularInline):
    model = ChecklistItem
    extra = 0


@admin.register(Locacao)
class LocacaoAdmin(admin.ModelAdmin):
    list_display = ['recurso', 'medico', 'inicio', 'fim', 'status', 'valor', 'clinica']
    list_filter = ['status', 'clinica']
    inlines = [EquipamentoInline, ChecklistInline]


admin.site.register(ItemComposicao)
