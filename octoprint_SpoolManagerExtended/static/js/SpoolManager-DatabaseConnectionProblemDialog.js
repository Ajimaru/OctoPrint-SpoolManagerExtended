/**
 * Dialog shown when the database cannot be reached or read.
 *
 * Author: Ajimaru, based on work of OllisGit
 * License: AGPLv3
 */

/**
 * Explains a database connection problem reported by the server.
 *
 * @constructor
 */
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
function SpoolManagerExtendedDatabaseConnectionProblemDialog() {
    var self = this;

    self.apiClient = null;

    self.problemDialog = null;
    self.closeDialogHandler = null;

    self.dialogTitle = ko.observable();
    self.dialogMessage = ko.observable();

    self.isVisible = false;

    /////////////////////////////////////////////////////////////////////////////////////////////////// INIT

    /**
     * Keeps the API client for later calls.
     *
     * @param {Object} apiClient - SpoolManagerExtendedAPIClient.
     */
    self.init = function (apiClient) {
        self.apiClient = apiClient;

        self.problemDialog = $("#spmx-dialog_spoolManager_databaseConnectionProblem");
    };

    /**
     * Whether init() has run.
     *
     * @returns {boolean} True once initialized.
     */
    self.isInitialized = function () {
        return self.apiClient != null;
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// SHOW DIALOG
    /**
     * Opens the dialog unless it is shown already.
     *
     * @param {Object} problemResponseData - Problem description from the server.
     * @param {Function} closeDialogHandler - Called on close.
     */
    self.showDialog = function (problemResponseData, closeDialogHandler) {
        if (this.isVisible == true) {
            return; // already visible
        }
        self.closeDialogHandler = closeDialogHandler;
        // Bind problem message
        var title = problemResponseData.title;
        var message = problemResponseData.message;

        self.dialogTitle(title);
        self.dialogMessage(message);

        self.problemDialog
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
        self.isVisible = true;
    };

    /////////////////////////////////////////////////////////////////////////////////////////////////// CLOSE
    /** Confirms the message and closes the dialog. */
    self.closeDialog = function () {
        self.apiClient.confirmDatabaseProblemMessage(function (_response) {
            // nothing special to do
        });
        self.problemDialog.modal("hide");
        self.isVisible = false;
        self.closeDialogHandler();
    };
}
