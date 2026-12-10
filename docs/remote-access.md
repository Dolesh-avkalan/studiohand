# Remote access, step by step

Use this when your agent runs **somewhere else**: on another computer or in the cloud. An agent on the same PC doesn't need it.

Your PC is usually not reachable from outside. So both sides meet at a small program in between, the *broker*. It runs in
**your own** [Cloudflare](https://www.cloudflare.com) account. It passes the messages on and can't read them
(except with the [MCP link](#or-use-an-mcp-link), which you can switch on).

```
 your agent  ──encrypted──>  broker (your Cloudflare account)  <──encrypted──  Studiohand on your PC
```

You need a free Cloudflare account and a few minutes. You don't need your own website or domain, and you don't have to
install anything else or open a port on your router.

## 1. Make a Cloudflare account

Already have one? Go to step 2.

1. Open [dash.cloudflare.com/sign-up](https://dash.cloudflare.com/sign-up) and make an account.
2. **Confirm your email.** Cloudflare sends you a message with a link. Press it now: the upload can fail without it.
3. If Cloudflare offers to add a website or a paid plan, skip it.

## 2. Turn it on

In Studiohand press **Connect an agent** > **Somewhere else** > **Turn on remote access**.

![The window before the start](images/remote-1-start.png)

It then works through four steps by itself:

| Step | What happens | What you do |
|---|---|---|
| Get the tools | Downloads Cloudflare's own upload tool, and Node.js if this PC has none. Only the first time | wait |
| Sign in to Cloudflare | Your browser opens Cloudflare's page | **sign in and press Allow** |
| Put the broker on your account | Uploads it as `studiohand-broker` | wait |
| Connect this PC | Gives the broker its key and connects | wait |

![Waiting for the sign-in](images/remote-2-sign-in.png)

The page in your browser asks whether *Wrangler* may use your account. That is Cloudflare's upload tool. Studiohand never sees
your Cloudflare password. If you have several Cloudflare accounts, the window asks which one to use.

## 3. Connect your agent

1. Press **Copy** and paste the text to your agent. It holds the address, and no keys.
2. The agent asks to connect. The window shows its name and a code.
3. Copy the code to the agent. Done.

![An agent asks to connect](images/remote-3-code.png)

Give the code only to the agent you are connecting. It works once and ends after 10 minutes.

## Or use an MCP link

Some apps take a link instead of running commands, for example Claude and ChatGPT with custom connectors. The link is off until
you switch it on.

1. **Connect an agent** > **Somewhere else** > **Turn on the link**. Does it say *Press Update above first*? Do that once.
2. Copy the address. It ends in `/mcp`.
3. Add it in your app as a custom connector or MCP server. Leave fields for a client ID or secret empty. Not every app or plan
   allows custom connectors.
4. The app opens a page in your browser. Type in the code that the Studiohand window shows. Done.

![The link in the window](images/remote-4-link.png)

![The page in the browser](images/remote-5-sign-in-page.png)

**What is different:** the connection is encrypted on the way (HTTPS), but the broker in your Cloudflare account has to open these
messages to pass them on. The app's company also sees what its agent does, as always. Agents paired with steps 1 to 3 above stay
fully encrypted, even while the link is on.

The address alone opens nothing: without the code from your window, nobody gets in. Each app shows up under **Agents elsewhere**, where
**Remove** ends it at once. Work that takes longer than 40 seconds goes on in the background, and the app asks again for the result.

**ChatGPT says it can't reach Studiohand?** In a long chat it sometimes leaves the plugin out of a message. Type `@Studiohand`, pick it
from the list and send the message again.

## What it costs

The broker is made for Cloudflare's free plan, and that was enough for one PC. The free plan has daily limits, for example
100,000 requests a day (checked December 2026: [Workers](https://developers.cloudflare.com/workers/platform/limits/),
[Durable Objects](https://developers.cloudflare.com/durable-objects/platform/pricing/)). When a limit is reached, remote access
stops until midnight UTC. Agents on the same PC keep working. On a paid Cloudflare plan, its prices apply.

## When something stops

**Closing the Studiohand window closes the connection.** Agents can't reach the PC until you open it again; the pairing is kept,
so nobody has to connect again. The same goes for a PC that is off or asleep. Minimise the window to keep working.

Press **Try again** after each fix: it goes on where it can.

| The window says | Do this |
|---|---|
| The sign-in did not finish | Press **Try again**, and press **Allow** in the browser. Closed the page by accident? Same thing |
| Confirm your email address first | Press the link in Cloudflare's message. Not there? Look in spam, or send it again from the dashboard |
| Cloudflare wants you to pick a name | Press **Open that page** and pick any name. It becomes part of your address |
| This Cloudflare account already has a Studiohand broker | Another PC uses it. **Use it for this PC** cuts that PC and its agents off. For both, see [Several PCs](setup.md#several-pcs) |
| The new address does not answer yet | New addresses can take a minute. Wait, then try again |
| Cloudflare's tool could not be downloaded | Check the internet connection. In an office, a firewall may block `registry.npmjs.org` or `nodejs.org` |

With the MCP link:

| You see | Do this |
|---|---|
| "Open Studiohand on your PC" in the browser | Press **Connect an agent** in the window, then reload the page |
| The app can't reach the link | Studiohand must be running on the PC, with the link on |
| "This link is not valid any more" | Remove Studiohand from the app and add it again |

Still stuck? Open an [issue](https://github.com/Dolesh-avkalan/studiohand/issues) with the text from the window.

## Turn it off or remove it

- **One agent:** **Agents elsewhere** > **Remove**. Its key stops working.
- **Only the link:** **Turn off the link**. Paired agents keep working.
- **Pause remote access:** **Connect an agent** > **Somewhere else** > **Turn off remote access** disconnects this PC.
- **Remove it completely:** turn it off first. Then open the [Cloudflare dashboard](https://dash.cloudflare.com/), find
  `studiohand-broker` under **Workers & Pages**, and delete it in its settings.
- Cloudflare's tool stays signed in on this PC. To sign it out, run `npx wrangler logout` (needs Node.js).
