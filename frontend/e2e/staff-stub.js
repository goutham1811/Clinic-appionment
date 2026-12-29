// Signing in as front-desk staff, for the specs that stub the staff routes themselves.
export async function signInStaff(page, screen = "schedule") {
  await page.goto(`/#/sign-in/staff?next=staff/${screen}`);
  await page.getByLabel("Email").fill("desk@example.test");
  await page.getByLabel("Password").fill("not-a-real-password");
  await page.getByLabel("Authenticator code").fill("000000");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
}
