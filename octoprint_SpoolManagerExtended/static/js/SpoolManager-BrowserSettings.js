/**
 * What each browser remembers of the spool table: rows per page and visible columns.
 *
 * Author: Ajimaru, based on work of OllisGit
 * License: AGPLv3
 */

/**
 * Reads and stores the table settings of this browser.
 *
 * @constructor
 * @param {?Storage} storage - localStorage, or null where the browser has none.
 */
// eslint-disable-next-line no-unused-vars -- used by the plugin's other JS files
function SpoolManagerExtendedBrowserSettings(storage) {
    var self = this;

    var PAGE_SIZE_KEY = "spoolmanager.table.selectedPageSize";
    var COLUMN_KEY_PREFIX = "spoolmanager.table.visible.";
    var DEFAULT_PAGE_SIZE = 25;

    /**
     * Rows per page. The storage only holds text, but the options of the select are numbers
     * (except "all"): with "25" instead of 25 it would show its default.
     *
     * @returns {number|string} Stored size, 25 without a usable one.
     */
    self.pageSize = function () {
        var storedPageSize = storage ? storage[PAGE_SIZE_KEY] : null;
        if (storedPageSize == "all") {
            return "all";
        }
        return Number(storedPageSize) > 0 ? Number(storedPageSize) : DEFAULT_PAGE_SIZE;
    };

    /**
     * Stores the rows per page.
     *
     * @param {number|string} pageSize - Chosen size.
     */
    self.storePageSize = function (pageSize) {
        if (storage) {
            storage[PAGE_SIZE_KEY] = pageSize;
        }
    };

    /**
     * Restores which columns are visible and stores every change.
     *
     * @param {Object} columnVisibility - Observable per column, holding its default.
     */
    self.bindColumnVisibility = function (columnVisibility) {
        if (!storage) {
            return;
        }
        Object.keys(columnVisibility).forEach(function (columnName) {
            var storageKey = COLUMN_KEY_PREFIX + columnName;
            if (storage[storageKey] != null) {
                columnVisibility[columnName](storage[storageKey] == "true");
            }
            columnVisibility[columnName].subscribe(function (isVisible) {
                storage[storageKey] = isVisible;
            });
        });
    };
}
