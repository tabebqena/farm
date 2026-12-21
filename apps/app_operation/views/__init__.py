"""Public view namespace for the operation app.

Re-exports the operation list / detail / create / edit / reverse views, the
adjustment and invoice-item views and payment-recording views so they can
be imported from ``apps.app_operation.views``.
"""

from .adjustment import (
    RecordAccountingAdjustmentView,
    RecordItemAdjustmentView,
    ReverseAdjustmentView,
    ReverseExpenseLineAdjustmentView,
    ReverseItemAdjustmentView,
    ReversePriceAdjustmentView,
)
from .adjustments_list import AdjustmentsListView
from .attachments import (
    OperationAttachmentDownloadView,
    OperationAttachmentUploadView,
)
from .create_operation import (
    BirthCreateView,
    DeathCreateView,
    EvaluationCreateView,
    ExpenseCreateView,
    OperationCreateView,
    cancel_purchase_wizard_view,
    cancel_sale_wizard_view,
    purchase_add_item_view,
    purchase_delete_item_view,
    purchase_invoice_view,
    purchase_select_template_view,
    purchase_submit_view,
    purchase_wizard_view,
    sale_add_item_view,
    sale_delete_item_view,
    sale_invoice_view,
    sale_select_product_view,
    sale_submit_view,
    sale_wizard_view,
)
from .balance_history import EntityBalanceHistoryFragmentView
from .delete import OperationHardDeleteView
from .detail import OperationDetailView
from .edit import OperationUpdateView
from .expense_lines import (
    ExpenseLineAddView,
    ExpenseLineEditView,
    ExpenseLineRemoveView,
)
from .export import (
    AllOperationsExportCsvView,
    AllOperationsExportPdfView,
    OperationExportCsvView,
    OperationExportMarkdownView,
    OperationExportPdfView,
)
from .invoice_items import InvoiceItemsListView, OperationItemsFragmentView
from .list import AllOperationsListView, OperationListView
from .record_transaction import (
    RecordTransactionPaymentView,
    RecordTransactionRepaymentView,
)
from .reverse import OperationReverseView

__all__ = [
    "AdjustmentsListView",
    "EntityBalanceHistoryFragmentView",
    "InvoiceItemsListView",
    "OperationItemsFragmentView",
    "OperationAttachmentUploadView",
    "OperationAttachmentDownloadView",
    "AllOperationsListView",
    "OperationListView",
    "OperationExportCsvView",
    "OperationExportMarkdownView",
    "OperationExportPdfView",
    "AllOperationsExportCsvView",
    "AllOperationsExportPdfView",
    "OperationUpdateView",
    "OperationCreateView",
    "ExpenseLineAddView",
    "ExpenseLineEditView",
    "ExpenseLineRemoveView",
    "BirthCreateView",
    "DeathCreateView",
    "ExpenseCreateView",
    "EvaluationCreateView",
    "purchase_wizard_view",
    "cancel_purchase_wizard_view",
    "purchase_invoice_view",
    "purchase_select_template_view",
    "purchase_add_item_view",
    "purchase_delete_item_view",
    "purchase_submit_view",
    "sale_wizard_view",
    "cancel_sale_wizard_view",
    "sale_invoice_view",
    "sale_select_product_view",
    "sale_add_item_view",
    "sale_delete_item_view",
    "sale_submit_view",
    "OperationDetailView",
    "OperationHardDeleteView",
    "OperationReverseView",
    "RecordTransactionRepaymentView",
    "RecordTransactionPaymentView",
    "RecordAccountingAdjustmentView",
    "RecordItemAdjustmentView",
    "ReverseAdjustmentView",
    "ReverseExpenseLineAdjustmentView",
    "ReverseItemAdjustmentView",
    "ReversePriceAdjustmentView",
]
