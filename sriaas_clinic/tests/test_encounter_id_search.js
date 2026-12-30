const assert = require("node:assert/strict");
const buttons = {};
const routes = [];
global.__ = (text) => text;
global.frappe = {
    listview_settings: {},
    set_route: (...args) => routes.push(args),
    prompt: (_, submit) => {
        submit({ encounter_id: "  " });
        submit({ encounter_id: "  TEST-123 " });
    },
};
require("../public/js/patient_encounter_list.js");
frappe.listview_settings["Patient Encounter"].onload({
    page: { add_inner_button: (label, action) => { buttons[label] = action; } },
});
buttons["Search by Exact Encounter ID"]();
assert.deepEqual(routes, [["query-report", "Patient Encounter Operations"]]);
assert.deepEqual(frappe.route_options, { sr_pe_id: "TEST-123" });
