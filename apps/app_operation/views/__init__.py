"""Public view namespace for the operation app.

Re-exports the operation list / detail / create / edit / reverse views, the
adjustment and invoice-item views, payment-recording views and the
financial-period views so they can be imported from ``apps.app_operation.views``.
"""

from .adjustment import (
    RecordAccountingAdjustmentView,
    RecordItemAdjustmentView,
    ReverseAdjustmentView,
    ReverseItemAdjustmentView,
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
from .delete import OperationHardDeleteView
from .detail import OperationDetailView
from .edit import OperationUpdateView
from .export import (
    AllOperationsExportCsvView,
    AllOperationsExportPdfView,
    OperationExportCsvView,
    OperationExportMarkdownView,
    OperationExportPdfView,
)
from .invoice_items import InvoiceItemsListView
from .list import AllOperationsListView, OperationListView
from .period import (
    PeriodCloseView,
    PeriodDetailView,
    PeriodLedgerView,
    PeriodListView,
)
from .record_transaction import (
    RecordTransactionPaymentView,
    RecordTransactionRepaymentView,
)
from .reverse import OperationReverseView

__all__ = [
    "AdjustmentsListView",
    "InvoiceItemsListView",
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
    "BirthCreateView",
    "DeathCreateView",
    "ExpenseCreateView",
    "EvaluationCreateView",
    "PeriodListView",
    "PeriodDetailView",
    "PeriodCloseView",
    "PeriodLedgerView",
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
    "ReverseItemAdjustmentView",
]
