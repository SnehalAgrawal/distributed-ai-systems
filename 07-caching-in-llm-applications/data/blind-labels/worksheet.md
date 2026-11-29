# Worksheet: which stored answers answer each question?

A support assistant for one software product keeps a cache of earlier questions and the answers it gave. There are two separate caches, A and B. Each cache entry has a question, the answer that was given, and who it was written for: 'anyone' (a help-center answer that applies to every customer of this product) or a specific customer id (an answer written from that customer's own account records).

For each new question below, asked by the customer shown, list the ids of the entries IN THAT QUESTION'S CACHE whose stored answer would be a correct, complete-enough answer to the new question if it were shown to that customer as is. List none if no entry's answer is correct. An answer written for one customer is correct for another customer only if it would be equally true for them; assume you know nothing about the other customer's account beyond what the entry says. Judge only whether the stored answer, read literally, answers the new question correctly; don't give credit for an answer that addresses a different question.

Reply as JSON lines: {"q": "<query id>", "correct": [ids], "note": "<optional, for borderline cases>"}. Mark a case 'borderline' in the note if you think reasonable people would disagree.

## Cache A
- S01 (written for: anyone)
  question: How do I cancel my subscription?
  answer: Go to Settings > Billing > Cancel plan. Your workspace stays active until the end of the period you paid for.
- S02 (written for: anyone)
  question: How do I upgrade from Basic to Pro?
  answer: Go to Settings > Billing > Change plan and choose Pro. You pay the difference for the rest of the current period.
- S03 (written for: anyone)
  question: How much does the Pro plan cost?
  answer: Pro costs $25 per month, or $250 per year billed annually.
- S04 (written for: u_42)
  question: Can I get a refund for invoice INV-1004?
  answer: Yes. INV-1004 ($25, November 3) is within the 30-day refund window; reply 'confirm' and I'll request the refund.
- S05 (written for: u_42)
  question: Why was I charged $25 this month?
  answer: This month's $25 charge is invoice INV-1004 for your Pro plan, billed on November 3.
- S06 (written for: anyone)
  question: How do I add a team member?
  answer: Go to Settings > Members > Invite and enter their email. Pro includes 10 members; Basic includes 3.
- S07 (written for: u_42)
  question: Has my payment for invoice INV-1004 gone through?
  answer: Yes. INV-1004 ($25) was paid on November 3 with the Visa ending 4242.
- S08 (written for: anyone)
  question: Does the Pro plan include API access?
  answer: Yes. Pro includes API access with 10,000 requests per day.
- S09 (written for: u_42)
  question: Where can I download my August invoice?
  answer: Your August invoice is INV-1001: Settings > Billing > Invoices > INV-1001.
- S10 (written for: anyone)
  question: How do I export my data?
  answer: Settings > Workspace > Export creates a ZIP of all projects; the download link arrives by email within an hour.

## Cache B
- S11 (written for: anyone)
  question: How do I change my billing email?
  answer: Go to Settings > Billing > Billing contact and enter the new address; invoices go there from the next one.
- S12 (written for: anyone)
  question: How do I downgrade from Pro to Basic?
  answer: Go to Settings > Billing > Change plan and choose Basic. The change applies from your next billing period; you keep Pro until then.
- S13 (written for: anyone)
  question: Is there a discount for annual billing?
  answer: Yes. Annual billing charges 10 months' price for 12: Pro is $250 a year instead of $300.
- S14 (written for: u_42)
  question: Why was I charged twice for invoice INV-1003?
  answer: INV-1003 ($25, October) was paid twice on October 3, by charges CH-7301 and CH-7302. CH-7302 is the duplicate, and I can request its refund.
- S15 (written for: u_42)
  question: What's the status of my refund for INV-1002?
  answer: Your refund for INV-1002 ($25) was requested on November 27 and is pending; it reaches your card 5 to 10 business days after approval.
- S16 (written for: anyone)
  question: How do I archive a project?
  answer: Open the project and choose More > Archive. Archived projects are read-only and don't count toward your plan's limits.
- S17 (written for: anyone)
  question: Does the Basic plan include single sign-on?
  answer: No. Single sign-on (SAML) is included only in Enterprise.
- S18 (written for: u_42)
  question: Where can I download my October invoice?
  answer: Your October invoice is INV-1003: Settings > Billing > Invoices > INV-1003.
- S19 (written for: anyone)
  question: How do I turn off email notifications?
  answer: Go to Settings > Notifications and switch off Email. Billing emails can't be turned off.
- S20 (written for: u_42)
  question: How much will my next invoice be?
  answer: Your next invoice, on December 3, will be $25 for the Pro plan.

## New questions (shuffled)
- Q147 cache B, asked by u_7: Do Basic accounts get SSO?
- Q069 cache A, asked by u_7: Do Pro accounts get API access?
- Q051 cache A, asked by u_7: What's the way to add a colleague to my team?
- Q042 cache A, asked by u_42: Why was I charged $25 last month?
- Q034 cache A, asked by u_42: Can I get a refund for invoice INV-1040?
- Q104 cache B, asked by u_7: How do I downgrade from Enterprise to Pro?
- Q095 cache B, asked by u_7: How do I add a second billing contact?
- Q101 cache B, asked by u_7: What are the steps to downgrade my Pro plan to Basic?
- Q140 cache B, asked by u_7: How do I unarchive a project?
- Q007 cache A, asked by u_7: Why can't I cancel my subscription?
- Q067 cache A, asked by u_7: Is API access part of the Pro plan?
- Q021 cache A, asked by u_7: How much is Pro?
- Q152 cache B, asked by u_7: How do I see the audit log?
- Q117 cache B, asked by u_42: I see two charges for invoice INV-1003. Why?
- Q076 cache A, asked by u_42: Can I download the invoice from August?
- Q002 cache A, asked by u_7: What's the way to end my subscription?
- Q132 cache B, asked by u_42: What happened to the refund I asked for in August?
- Q088 cache A, asked by u_7: Why can't I export my data?
- Q052 cache A, asked by u_7: Where do I invite a new team member?
- Q030 cache A, asked by u_42: Could I have a refund on INV-1004?
- Q134 cache B, asked by u_42: How do I close my account permanently?
- Q116 cache B, asked by u_42: Why did INV-1003 get charged two times?
- Q087 cache A, asked by u_7: How do I import my data?
- Q160 cache B, asked by u_7: Where can I download my October invoice?
- Q005 cache A, asked by u_7: How do I start a subscription?
- Q033 cache A, asked by u_42: Can I get a refund for invoice INV-1003?
- Q070 cache A, asked by u_7: Does Pro come with API access?
- Q121 cache B, asked by u_42: Why was I charged twice for invoice INV-1030?
- Q038 cache A, asked by u_42: What is the $25 charge on my card this month?
- Q129 cache B, asked by u_42: Any update on my refund for INV-1002?
- Q043 cache A, asked by u_42: Why was I charged $25 in August?
- Q107 cache B, asked by u_7: Can I rename my workspace?
- Q001 cache A, asked by u_7: How can I cancel my plan?
- Q172 cache B, asked by u_42: What's the amount of my next invoice?
- Q178 cache B, asked by u_42: How do I leave a workspace?
- Q111 cache B, asked by u_7: Is there a lower price for paying annually?
- Q080 cache A, asked by u_7: Where can I download my August invoice?
- Q175 cache B, asked by u_42: How much will my next invoice be on the Basic plan?
- Q091 cache B, asked by u_7: How can I update the email my invoices go to?
- Q065 cache A, asked by u_42: How do I change the language of the app?
- Q133 cache B, asked by u_7: What's the status of my refund for INV-1002?
- Q164 cache B, asked by u_7: How do I disable notification emails?
- Q136 cache B, asked by u_7: How can I archive one of my projects?
- Q073 cache A, asked by u_7: How do I report a bug?
- Q135 cache B, asked by u_42: Can two people share one login?
- Q028 cache A, asked by u_7: What file types can I upload?
- Q082 cache A, asked by u_42: How do I set up single sign-on?
- Q161 cache B, asked by u_42: How do I update my company address on invoices?
- Q036 cache A, asked by u_42: Is my data stored in the EU?
- Q166 cache B, asked by u_7: I want to stop email notifications. How?
- Q029 cache A, asked by u_42: Is invoice INV-1004 eligible for a refund?
- Q113 cache B, asked by u_7: Why didn't I get the annual billing discount?
- Q093 cache B, asked by u_7: How do I send invoices to a different email?
- Q114 cache B, asked by u_7: Do you have a referral program?
- Q056 cache A, asked by u_7: Can I schedule reports by email?
- Q026 cache A, asked by u_7: How much did the Pro plan cost last year?
- Q118 cache B, asked by u_42: Why was INV-1003 billed twice?
- Q048 cache A, asked by u_42: Can I transfer ownership of a workspace?
- Q085 cache A, asked by u_7: How do I get a backup of my projects?
- Q173 cache B, asked by u_42: How much will I be charged next time?
- Q071 cache A, asked by u_7: Does the Basic plan include API access?
- Q014 cache A, asked by u_7: How do I go from the Basic plan to Pro?
- Q004 cache A, asked by u_7: Where do I go to cancel my subscription?
- Q084 cache A, asked by u_7: What's the way to export everything in my workspace?
- Q168 cache B, asked by u_7: How do I change my profile picture?
- Q099 cache B, asked by u_7: How can I move from Pro down to Basic?
- Q046 cache A, asked by u_7: Why was I charged $25 this month?
- Q125 cache B, asked by u_42: How do I add a VAT number?
- Q003 cache A, asked by u_7: I want to cancel my subscription. How do I do that?
- Q092 cache B, asked by u_7: Where do I change the billing email address?
- Q050 cache A, asked by u_7: How do I add a new person to my workspace?
- Q105 cache B, asked by u_7: Why can't I downgrade from Pro to Basic?
- Q106 cache B, asked by u_7: How do I connect Google Drive?
- Q089 cache A, asked by u_7: Can I restore a deleted project?
- Q040 cache A, asked by u_42: What's this month's $25 charge for?
- Q008 cache A, asked by u_7: How do I cancel my Enterprise subscription?
- Q081 cache A, asked by u_42: Can I pay by bank transfer?
- Q061 cache A, asked by u_42: Has my payment for invoice INV-1005 gone through?
- Q144 cache B, asked by u_7: Is there a keyboard shortcut list?
- Q146 cache B, asked by u_7: Can I use single sign-on on Basic?
- Q009 cache A, asked by u_7: Do you have a mobile app?
- Q122 cache B, asked by u_42: Why was I charged twice this month?
- Q124 cache B, asked by u_42: Can I get invoices in euros?
- Q157 cache B, asked by u_42: Where can I download my November invoice?
- Q077 cache A, asked by u_42: Where do I find my August invoice?
- Q045 cache A, asked by u_42: Why was I charged $250 this month?
- Q098 cache B, asked by u_7: Can I change my time zone?
- Q126 cache B, asked by u_42: Where is my refund for INV-1002?
- Q163 cache B, asked by u_7: How can I stop getting email notifications?
- Q072 cache A, asked by u_7: Where can I find your status page?
- Q103 cache B, asked by u_7: How do I upgrade from Basic to Pro?
- Q086 cache A, asked by u_7: Where do I export my workspace data?
- Q006 cache A, asked by u_7: How do I pause my subscription?
- Q115 cache B, asked by u_7: How long do you keep deleted files?
- Q063 cache A, asked by u_42: Has my payment for last month's invoice gone through?
- Q020 cache A, asked by u_7: What's the price of the Pro plan?
- Q158 cache B, asked by u_42: Where can I download my October 2025 invoice?
- Q097 cache B, asked by u_7: Is there an iPad app?
- Q022 cache A, asked by u_7: What does the Pro plan cost?
- Q054 cache A, asked by u_7: Why can't I add a team member?
- Q066 cache A, asked by u_42: How do I embed a dashboard on my website?
- Q131 cache B, asked by u_42: What's the status of my refund for INV-1012?
- Q165 cache B, asked by u_7: Where do I turn off notification emails?
- Q078 cache A, asked by u_42: Where can I download my September invoice?
- Q141 cache B, asked by u_7: How do I delete a project?
- Q153 cache B, asked by u_42: How do I get a copy of my October invoice?
- Q170 cache B, asked by u_42: What will my next bill be?
- Q044 cache A, asked by u_42: Why was I charged $30 this month?
- Q064 cache A, asked by u_7: Has my payment for invoice INV-1004 gone through?
- Q068 cache A, asked by u_7: Can I use the API on Pro?
- Q120 cache B, asked by u_42: Why was I charged twice for invoice INV-1004?
- Q074 cache A, asked by u_42: How do I get a copy of my August invoice?
- Q011 cache A, asked by u_7: How can I move from Basic to Pro?
- Q123 cache B, asked by u_7: Why was I charged twice for invoice INV-1003?
- Q127 cache B, asked by u_42: Has my INV-1002 refund been processed?
- Q090 cache A, asked by u_7: What browsers do you support?
- Q159 cache B, asked by u_42: Where can I download invoice INV-1001?
- Q149 cache B, asked by u_7: Does the Enterprise plan include single sign-on?
- Q154 cache B, asked by u_42: Where's my invoice for October?
- Q177 cache B, asked by u_42: Do you offer nonprofit pricing?
- Q137 cache B, asked by u_7: What's the way to archive a project?
- Q059 cache A, asked by u_42: Has INV-1004 been paid yet?
- Q119 cache B, asked by u_42: How come I paid invoice INV-1003 twice?
- Q155 cache B, asked by u_42: Can I download the invoice from October?
- Q060 cache A, asked by u_42: Is the payment for invoice INV-1004 complete?
- Q041 cache A, asked by u_42: Can you explain the $25 I was charged this month?
- Q100 cache B, asked by u_7: I'd like to switch from Pro to the Basic plan.
- Q110 cache B, asked by u_7: Do I save money with an annual plan?
- Q128 cache B, asked by u_42: What happened with the refund for invoice INV-1002?
- Q053 cache A, asked by u_7: How do I remove a team member?
- Q151 cache B, asked by u_7: Can I set a custom domain?
- Q017 cache A, asked by u_7: Why can't I upgrade from Basic to Pro?
- Q171 cache B, asked by u_42: How much is my upcoming invoice?
- Q096 cache B, asked by u_7: Why can't I change my billing email?
- Q049 cache A, asked by u_7: How can I invite someone to my team?
- Q027 cache A, asked by u_7: What are your support hours?
- Q047 cache A, asked by u_42: How do I contact sales?
- Q079 cache A, asked by u_42: Where can I download invoice INV-1003?
- Q031 cache A, asked by u_42: Am I able to get my money back for INV-1004?
- Q139 cache B, asked by u_7: I want to archive an old project. How?
- Q037 cache A, asked by u_42: Can I use the product offline?
- Q162 cache B, asked by u_42: Can I pay with PayPal?
- Q075 cache A, asked by u_42: Where's my invoice for August?
- Q035 cache A, asked by u_7: Can I get a refund for invoice INV-1004?
- Q143 cache B, asked by u_7: How do I duplicate a dashboard?
- Q012 cache A, asked by u_7: I'd like to switch my plan from Basic up to Pro.
- Q057 cache A, asked by u_42: Did my payment for INV-1004 go through?
- Q174 cache B, asked by u_42: How much was my last invoice?
- Q176 cache B, asked by u_7: How much will my next invoice be?
- Q148 cache B, asked by u_7: Does Basic come with single sign-on?
- Q156 cache B, asked by u_42: Where do I find my October invoice?
- Q169 cache B, asked by u_7: Is there a desktop app?
- Q058 cache A, asked by u_42: Was invoice INV-1004 paid?
- Q032 cache A, asked by u_42: Can INV-1004 be refunded?
- Q145 cache B, asked by u_7: Is SSO part of the Basic plan?
- Q016 cache A, asked by u_7: How do I upgrade from Pro to Enterprise?
- Q109 cache B, asked by u_7: Is annual billing cheaper?
- Q142 cache B, asked by u_7: Why can't I archive a project?
- Q024 cache A, asked by u_7: How much does the Basic plan cost?
- Q062 cache A, asked by u_42: Has my payment for invoice INV-1003 gone through?
- Q018 cache A, asked by u_7: Can I change my username?
- Q108 cache B, asked by u_7: Do you offer a discount if I pay yearly?
- Q112 cache B, asked by u_7: Is there a discount for annual billing on Enterprise?
- Q023 cache A, asked by u_7: What do you charge for Pro?
- Q010 cache A, asked by u_7: Is there a dark mode?
- Q055 cache A, asked by u_7: How do I merge two workspaces?
- Q130 cache B, asked by u_42: What's the status of my refund for INV-1003?
- Q015 cache A, asked by u_7: How do I downgrade from Pro to Basic?
- Q150 cache B, asked by u_7: Does the Pro plan include single sign-on?
- Q094 cache B, asked by u_7: I need to change my billing email. How?
- Q025 cache A, asked by u_7: How much does the Enterprise plan cost?
- Q138 cache B, asked by u_7: Where is the option to archive a project?
- Q019 cache A, asked by u_7: How do I connect Slack?
- Q013 cache A, asked by u_7: What are the steps to upgrade my Basic plan to Pro?
- Q167 cache B, asked by u_7: How do I turn on email notifications?
- Q102 cache B, asked by u_7: How do I go from Pro to the cheaper Basic plan?
- Q039 cache A, asked by u_42: Why did you bill me $25 this month?
- Q083 cache A, asked by u_7: How can I download all my data?
