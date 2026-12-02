from django.contrib import admin

from .models import ChecklistItem, ConsumoMaterial, ItemComposicao, Locacao, LocacaoEquipamento


class EquipamentoInline(admin.TabularInline):
    model = LocacaoEquipamento
    extra = 0


class ChecklistInline(admin.TabularInline):
    model = ChecklistItem
    extra = 0


class ConsumoInline(admin.TabularInline):
    model = ConsumoMaterial
    extra = 0
    readonly_fields = ['movimento']


@admin.register(Locacao)
class LocacaoAdmin(admin.ModelAdmin):
    list_display = ['recurso', 'medico', 'inicio', 'fim', 'status', 'valor', 'clinica']
    list_filter = ['status', 'clinica']
    inlines = [EquipamentoInline, ChecklistInline, ConsumoInline]


admin.site.register(ItemComposicao)
