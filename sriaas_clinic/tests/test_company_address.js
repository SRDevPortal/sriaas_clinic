const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
let handlers;
const context = {
    frappe: {
        session: { user: "agent@example.com" },
        ui: { form: { on: (doctype, events) => { assert.equal(doctype, "Address"); handlers = events; } } },
    },
    __: value => value,
};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../public/js/company_address.js"), "utf8"), context);
function check(user, doc, hidden, disabled) {
    context.frappe.session.user = user;
    const props = {};
    let saveDisabled = false;
    const frm = {
        doc,
        set_df_property: (field, prop, value) => { props[prop] = value; },
        disable_save: () => { saveDisabled = true; },
        set_intro: () => {},
    };
    handlers.refresh(frm);
    assert.equal(props.hidden, hidden);
    assert.equal(props.read_only, hidden);
    assert.equal(saveDisabled, disabled);
}
check("agent@example.com", { is_your_company_address: 0, links: [] }, 1, false);
check("manager@example.com", { is_your_company_address: 1, links: [] }, 1, true);
check("agent@example.com", { is_your_company_address: 0, links: [{link_doctype: "Company"}] }, 1, true);
check("Administrator", { is_your_company_address: 1, links: [] }, 0, false);
console.log("Company Address UI checks passed");
