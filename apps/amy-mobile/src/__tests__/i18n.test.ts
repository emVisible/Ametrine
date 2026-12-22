import { translate } from "../i18n";

describe("Amy i18n", () => {
  it("interpolates variables and returns localized copy", () => {
    expect(translate("zh", "inbox.greeting", { name: "thawn" })).toBe(
      "你好，thawn",
    );
    expect(translate("en", "pair.error", { msg: "bad" })).toBe(
      "Pairing failed: bad",
    );
    expect(translate("zh", "pair.codeLabel")).toBe("配对码");
    expect(translate("en", "settings.logout")).toBe("Sign out this device");
  });
});
