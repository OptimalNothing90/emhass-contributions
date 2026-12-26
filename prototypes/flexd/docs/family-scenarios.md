# Does it work for a family?

Fifteen situations from the life of two working adults, three children of 4, 9 and 15 and visiting grandparents, with two cars, sun
and a battery. They come from a review of 0.2.0 that played a week in such a house. Each has a test; the last column of
the second table says how to try what only people can tell.

| | What happens | It works when | Tests |
|---|---|---|---|
| 1 | Dishes at 20:30, breakfast at 07:00 | one press, the page says what to set at the machine, no message | `test_family_scenarios::test_the_dishes_for_breakfast` |
| 2 | A time was taken, and nobody has started the machine | nobody ever reads "done"; the page asks to look | `test_family_defects::test_done_is_said_only_when_it_is_known`, `test_page::test_nobody_has_said_that_it_ran` |
| 3 | Four loads on Saturday at 08:00, one of them urgent | all four are visible, the urgent one goes first, none runs twice | `test_page::test_a_washing_day`, `test_queue::test_an_urgent_load_goes_first`, `test_queue::test_a_double_press_is_one_load` |
| 4 | Somebody is there from 17:00 to 17:30 to take out the washing | it ends then, or flexd says why not | `test_queue::test_an_end_that_somebody_sees`, `test_queue::test_washing_ends_when_somebody_can_take_it_out`, `test_queue::test_nobody_is_at_home_at_noon` |
| 5 | Washing done at 14:00, and nobody moves it over | the dryer does not count as loaded, the task stays, one reminder | `test_family_scenarios::test_nobody_moves_it_over`, `test_fewer_presses::test_two_messages_and_no_third_one_the_next_day` |
| 6 | A sick child at 02:15, in the quiet hours | the start counts, and the next night is quiet again | `test_family_scenarios::test_a_sick_child_at_two` |
| 7 | The cheapest hours are 02:00 and 11:00, and everybody is out from 08:00 to 16:00 | no dryer in either; rules of its own do not open the night | `test_family_defects::test_own_rules_leave_a_dryer_its_quiet_night`, `test_queue::test_nobody_is_at_home_at_noon` |
| 8 | A child presses everything on the wall display | nothing that runs is ended or reported, no setting changes | `test_views::test_the_wall_view`, `test_views::test_what_each_view_may_do`, `test_views::test_the_server_keeps_the_rights` |
| 9 | Two adults have the same task open, and one answers late | it is done once, and a new load stays as it is | `test_fewer_presses::test_two_answers_at_once_are_one`, `test_page::test_an_old_card_does_not_call_off_the_next_load`, `test_views::test_what_somebody_else_has_done_since_stays` |
| 10 | A machine without a timer, 16:30 is best | "start it at 16:30", a reminder then, and no invented run | `test_fewer_presses::test_a_clock_and_no_timer_at_all`, `test_fewer_presses::test_a_machine_without_a_timer_needs_a_hand`, `test_fewer_presses::test_nobody_invents_that_it_runs` |
| 11 | One timer counts hours to the start, another to the end | each gets what it can be set to, and no limit is broken by rounding | `test_fewer_presses::test_what_to_set_at_the_machine`, `test_fewer_presses::test_no_step_of_the_timer_fits`, `test_fewer_presses::test_two_timers_keep_the_power_limit` |
| 12 | Longer quiet in the holidays, then an evening with guests | the exception ends by itself, the early time is for one load, the rules stay | `test_family_scenarios::test_holidays_and_then_guests`, `test_fewer_presses::test_holidays_are_sundays` |
| 13 | Ten days away | no messages, the wall shows nothing, the car goes on | `test_family_scenarios::test_ten_days_away`, `test_views::test_the_wall_says_what_to_do_now_and_nothing_about_later` |
| 14 | Two cars want 11 kW each and there are 12 | the failed car stays visible beside a valid plan, with the way to evcc | `test_family_scenarios::test_two_cars_and_too_little_power`, `test_page::test_cars_with_emhass_down` |
| 15 | EMHASS is away, then flexd for a day | the page tells one from the other, shows nothing old as new, and starts nothing late | `test_page::test_with_emhass_down`, `test_page::test_an_old_suggestion_does_not_turn_into_now`, `test_views::test_an_old_task_does_not_stay_on_the_wall`, `test_family_scenarios::test_a_day_without_flexd` |

## What only people can tell

| | Try this |
|---|---|
| 1 | Give the phone with the family's link to somebody who has never seen it, beside the loaded dishwasher. Say nothing. Do they set the right hours? |
| 3 | On a washing day, ask somebody who was out which load comes next. Can they tell from the page within ten seconds? |
| 5 | Do not tell anybody about the full machine. Does somebody move it over within the hour after the message? |
| 8 | Let a small child play with the wall display for five minutes. Then look: does everything still run as before? |
| 10 | Does whoever is at home hear the reminder, and not the one at the office? |
| 13 | Ask a guest to find out from the wall display when nobody will be at home. |
| 15 | Pull flexd's plug for a day. Did anybody miss a clean shirt? |

After four weeks one number counts: **how many tasks were done in time without anybody having to explain, remind or correct something?**

## What stays open

- Scenario 4 asked for at most 30 minutes in the drum. flexd allows 45 and cannot be set.
- Scenario 14 also wants somebody to need the car at once. evcc does that; flexd shows the way there and promises no range.
