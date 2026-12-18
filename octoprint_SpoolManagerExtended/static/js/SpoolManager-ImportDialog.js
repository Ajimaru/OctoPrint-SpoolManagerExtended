/**
 * Dialog that follows an import: progress, backups made and messages.
 *
 * Author: Ajimaru, based on work of OllisGit
 * License: AGPLv3
 */

/**
 * Status dialog of the CSV and database import.
 *
 * @constructor
 */
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
function SpoolManagerExtendedImportDialog() {
    const self = this;

    this.apiClient = null;

    this.importSpoolItemDialog = null;
    this.closeDialogHandler = null;

    this.importInProgress = ko.observable(false);
    this.importStatus = ko.observable();
    this.currentLineNumber = ko.observable();
    this.backupFilePath = ko.observable();
    this.backupSnapshotFilePath = ko.observable();
    this.successMessages = ko.observable();
    this.errorMessages = ko.observable();
    this.shouldTableReload = false;
    /////////////////////////////////////////////////////////////////////////////////////////////////// INIT

    /**
     * Keeps the API client for later calls.
     *
     * @param {Object} apiClient - SpoolManagerExtendedAPIClient.
     */
    this.init = function (apiClient) {
        self.apiClient = apiClient;

        self.importSpoolItemDialog = $("#spmx-dialog_spoolManager_csvImportStatus");
    };

    /**
     * Whether init() has run.
     *
     * @returns {boolean} True once initialized.
     */
    this.isInitialized = function () {
        return self.apiClient != null;
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// SHOW DIALOG
    /**
     * Opens the dialog while the import runs.
     *
     * @param {function(boolean)} closeDialogHandler - Called on close; true when the table should reload.
     */
    this.showDialog = function (closeDialogHandler) {
        self.closeDialogHandler = closeDialogHandler;

        // reset message
        self.importInProgress(false);
        self.importStatus("");
        self.currentLineNumber("");
        self.backupFilePath("");
        self.backupSnapshotFilePath("");
        self.successMessages("");
        self.errorMessages("");
        self.shouldTableReload = false;

        self.importSpoolItemDialog
            .modal({
                //minHeight: function() { return Math.max($.fn.modal.defaults.maxHeight() - 80, 250); }
                keyboard: false,
                clickClose: false,
                showClose: false,
                backdrop: "static"
            })
            .css({
                "width": "auto",
                "margin-left": function () {
                    return -($(this).width() / 2);
                }
            });
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// UPDATE TEXT
    /**
     * Shows a status update pushed by the server (`csvImportStatus`).
     *
     * @param {Object} importData - Status, line number, backup paths and messages.
     */
    this.updateText = function (importData) {
        if (!importData.importStatus) {
            return;
        }

        self.importStatus(importData.importStatus);
        switch (importData.importStatus) {
            case "running": {
                self.currentLineNumber(importData.currenLineNumber);
                self.successMessages(importData.successMessages);
                const errorMessage = importData.errorCollection.join(" <br> ");
                self.errorMessages(errorMessage);
                self.importInProgress(true);
                break;
            }
            case "finished": {
                // Final message statistic
                self.importInProgress(false);
                self.backupFilePath(importData.backupFilePath);
                self.backupSnapshotFilePath(importData.backupSnapshotFilePath);
                self.successMessages(importData.successMessages);
                const errorMessage = importData.errorCollection.join(" <br> ");
                self.errorMessages(errorMessage);

                self.shouldTableReload = true;
                break;
            }
            default:
        }
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// CLOSE
    /** Closes the dialog and calls the close handler. */
    this.closeDialog = function () {
        self.importSpoolItemDialog.modal("hide");

        self.closeDialogHandler(self.shouldTableReload);
    };
}
